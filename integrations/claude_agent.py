# -*- coding: utf-8 -*-
"""Запуск Claude Code (CLI) для чату в боті.

Claude завжди працює від звичайного користувача (власник теки проєкту), навіть коли бот — root.
Root-команди виконує сам бот через інструмент ``root_exec``: лише коли root увімкнено
і лише після підтвердження кожної команди людиною.

На кожне повідомлення — окремий процес ``claude -p``; розмова продовжується через --resume.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import pwd
import shutil
import signal
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

logger = logging.getLogger(__name__)

PROJECT_DIR = Path(__file__).resolve().parent.parent


def _project_owner() -> str:
    try:
        return pwd.getpwuid(PROJECT_DIR.stat().st_uid).pw_name
    except KeyError:
        return "root"


# Типово — власник теки проєкту.
CLAUDE_USER = os.getenv("CLAUDE_USER", "").strip() or _project_owner()
RUN_TIMEOUT_SEC = 45 * 60
ROOT_OUTPUT_LIMIT = 20000
_STREAM_LIMIT = 64 * 1024 * 1024
# Без docker і sudo: обидві групи — фактично root, а root тут іде лише через root_exec.
_EXTRA_GROUPS = ("adm", "users", "www-data")

_ALLOWED_TOOLS = (
    "Read",
    "Glob",
    "Grep",
    "Bash(journalctl -u:*)",
    "Bash(systemctl status:*)",
    "Bash(systemctl is-active:*)",
    "Bash(systemctl show:*)",
    "Bash(df:*)",
    "Bash(free:*)",
    "Bash(uptime:*)",
    # Підтвердження питає сам обробник _root_exec.
    "mcp__host__root_exec",
)
_DISALLOWED_TOOLS = (
    "AskUserQuestion",
    "EnterPlanMode",
    "ExitPlanMode",
    "ScheduleWakeup",
    "CronCreate",
)
_ASK_RULES = [
    "Read(**/.env)",
    "Read(**/.env.*)",
    "Read(~/.ssh/**)",
    "Read(~/.claude/**)",
    "Read(~/.docker/**)",
    "Read(~/.gnupg/**)",
    "Read(~/.config/**)",
    "Read(~/.bash_history)",
]

_SYSTEM_PROMPT = f"""\
Ти працюєш на домашньому сервері користувача через Telegram-бота hata_bot. \
Відповідай українською, коротко, простими словами і звичайним текстом: Telegram тут не показує \
Markdown, тож без таблиць, заголовків і зірочок. Користувач читає з телефона і не є програмістом.

Середовище: проєкт у {PROJECT_DIR}. Бот і HataOS працюють як systemd-сервіси hata-bot і \
hata-os (не Docker); у Docker працюють telegram-bot-api, hata-dess та інші. Не запускай \
hata-bot/hata-os через docker compose — буде друга копія бота.

Ти працюєш від користувача {CLAUDE_USER} без sudo і без docker. Усе, що потребує root або docker, \
виконуй інструментом root_exec. Він працює, лише якщо користувач увімкнув root кнопкою, і кожну \
команду користувач підтверджує. Якщо root вимкнено — поясни, навіщо він, і попроси увімкнути. \
Не шукай обхідних шляхів, якщо в доступі відмовлено.

Перезапуск hata-bot обриває і тебе. Роби його останньою дією, лише так: \
systemd-run sh -c "sleep 15; systemctl restart hata-bot" — і одразу завершуй відповідь. \
Фонові процеси після відповіді не живуть: не обіцяй стежити за чимось пізніше.
Не виводь у відповідь паролі, токени та ключі.
"""

_ROOT_TOOL = {
    "name": "root_exec",
    "description": (
        "Виконати bash-команду на сервері від root. Користувач бачить команду і підтверджує її. "
        "Потрібно для systemctl restart, docker, apt та файлів root."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "Команда bash"},
            "reason": {"type": "string", "description": "Навіщо вона, одним простим реченням"},
            "timeout_sec": {"type": "integer", "description": "Ліміт часу, 1-600, типово 120"},
        },
        "required": ["command", "reason"],
    },
}

# ask(назва, пояснення, повний_текст_дії) -> дозволено?
AskFn = Callable[[str, str, str], Awaitable[bool]]
ProgressFn = Callable[[str], Awaitable[None]]


@dataclass
class ClaudeResult:
    text: str
    session_id: str | None
    is_error: bool


def _home() -> str:
    try:
        return pwd.getpwnam(CLAUDE_USER).pw_dir
    except KeyError:
        return str(Path.home())


def find_claude() -> str | None:
    custom = os.getenv("CLAUDE_BIN", "").strip()
    for p in (custom, f"{_home()}/.local/bin/claude", shutil.which("claude") or ""):
        if p and os.path.isfile(p):
            return p
    return None


def _clean_env(home: str, user: str) -> dict[str, str]:
    """Мінімальне оточення: без токенів і паролів із .env бота."""
    return {
        "HOME": home,
        "USER": user,
        "LOGNAME": user,
        "SHELL": "/bin/bash",
        "PATH": f"{home}/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "LANG": os.getenv("LANG", "C.UTF-8"),
        "TERM": "dumb",
        "TZ": os.getenv("TZ", "Europe/Kyiv"),
    }


def _kill_group(proc: asyncio.subprocess.Process) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def describe_tool(name: str, data: dict) -> tuple[str, str, str]:
    """(назва, пояснення, повний текст) для запиту дозволу."""
    note = str(data.get("description") or "")
    path = str(data.get("file_path") or data.get("notebook_path") or "")
    if name == "Bash":
        return f"Виконати команду ({CLAUDE_USER})", note, str(data.get("command", ""))
    if name == "Edit":
        extra = "\n(усі збіги у файлі)" if data.get("replace_all") else ""
        return (
            "Змінити файл",
            path,
            f"{path}{extra}\n\n--- БУЛО\n{data.get('old_string', '')}\n\n+++ СТАНЕ\n{data.get('new_string', '')}",
        )
    if name == "Write":
        return "Записати файл повністю", path, f"{path}\n\n{data.get('content', '')}"
    if name == "Read":
        return "Прочитати файл", path, path
    return f"Інструмент {name}", note, json.dumps(data, ensure_ascii=False, indent=2)


def _progress_line(name: str, data: dict) -> str:
    if name == "mcp__host__root_exec":
        return f"🔐 {str(data.get('command', ''))[:150]}"
    if name == "Bash":
        return f"💻 {str(data.get('description') or data.get('command') or '')[:150]}"
    if name in ("Read", "Edit", "Write"):
        icon = "📖" if name == "Read" else "✏️"
        return f"{icon} {str(data.get('file_path', ''))[-150:]}"
    if name in ("Grep", "Glob"):
        return f"🔎 {str(data.get('pattern', ''))[:150]}"
    return f"🔧 {name}"


class ClaudeRun:
    def __init__(self, ask: AskFn, root_enabled: Callable[[], bool], progress: ProgressFn):
        self._ask = ask
        self._root_enabled = root_enabled
        self._progress = progress
        self._proc: asyncio.subprocess.Process | None = None
        self._write_lock = asyncio.Lock()
        self._pending: dict[str, asyncio.Task] = {}

    async def run(self, prompt: str, resume: str | None) -> ClaudeResult:
        binary = find_claude()
        if not binary:
            return ClaudeResult("Claude Code не знайдено на сервері.", resume, True)
        args = [
            binary, "-p",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--verbose",
            "--permission-mode", "default",
            "--permission-prompt-tool", "stdio",
            "--setting-sources", "",
            "--settings", json.dumps({"permissions": {"ask": _ASK_RULES}}),
            "--strict-mcp-config",
            "--mcp-config", json.dumps({"mcpServers": {"host": {"type": "sdk", "name": "host"}}}),
            "--allowedTools", ",".join(_ALLOWED_TOOLS),
            "--disallowedTools", ",".join(_DISALLOWED_TOOLS),
            "--append-system-prompt", _SYSTEM_PROMPT,
        ]
        if resume:
            args += ["--resume", resume]
        home = _home()
        env = _clean_env(home, CLAUDE_USER)
        env["MCP_TOOL_TIMEOUT"] = str(RUN_TIMEOUT_SEC * 1000)
        kwargs: dict = {}
        if os.geteuid() == 0:
            kwargs = {"user": CLAUDE_USER, "group": CLAUDE_USER, "extra_groups": list(_EXTRA_GROUPS)}
        self._proc = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(PROJECT_DIR),
            env=env,
            limit=_STREAM_LIMIT,
            start_new_session=True,
            **kwargs,
        )
        stderr_task = asyncio.create_task(self._proc.stderr.read())
        try:
            async with asyncio.timeout(RUN_TIMEOUT_SEC):
                await self._send(
                    {"type": "control_request", "request_id": "init",
                     "request": {"subtype": "initialize", "hooks": None}}
                )
                await self._send(
                    {"type": "user", "session_id": "", "parent_tool_use_id": None,
                     "message": {"role": "user", "content": prompt}}
                )
                result = await self._read_loop(resume)
                if result:
                    # Дати CLI самому дописати історію розмови.
                    self._proc.stdin.close()
                    try:
                        await asyncio.wait_for(self._proc.wait(), 15)
                    except asyncio.TimeoutError:
                        pass
                    return result
                err = (await stderr_task).decode("utf-8", "replace").strip()
                return ClaudeResult(f"Claude завершився без відповіді.\n{err[-1500:]}", resume, True)
        except TimeoutError:
            return ClaudeResult("Минув ліміт часу, роботу зупинено.", resume, True)
        finally:
            for t in list(self._pending.values()):
                t.cancel()
            _kill_group(self._proc)
            stderr_task.cancel()

    async def _send(self, obj: dict) -> None:
        async with self._write_lock:
            try:
                self._proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode())
                await self._proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                logger.warning("Claude: процес закрив stdin")

    async def _read_loop(self, session_id: str | None) -> ClaudeResult | None:
        async for raw in self._proc.stdout:
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            kind = msg.get("type")
            session_id = msg.get("session_id") or session_id
            if kind == "control_request":
                rid = msg.get("request_id", "")
                task = asyncio.create_task(self._on_control(rid, msg.get("request") or {}))
                self._pending[rid] = task
                task.add_done_callback(lambda _t, r=rid: self._pending.pop(r, None))
            elif kind == "control_cancel_request":
                task = self._pending.get(msg.get("request_id", ""))
                if task:
                    task.cancel()
            elif kind == "assistant":
                for block in (msg.get("message") or {}).get("content") or []:
                    if isinstance(block, dict) and block.get("type") == "tool_use":
                        await self._progress(
                            _progress_line(block.get("name", ""), block.get("input") or {})
                        )
            elif kind == "result":
                text = msg.get("result") or "; ".join(map(str, msg.get("errors") or []))
                return ClaudeResult(
                    text or f"Без тексту ({msg.get('subtype', '?')}).",
                    session_id,
                    bool(msg.get("is_error")),
                )
        return None

    async def _on_control(self, rid: str, req: dict) -> None:
        try:
            sub = req.get("subtype")
            if sub == "can_use_tool":
                payload = await self._can_use(req.get("tool_name", ""), req.get("input") or {})
            elif sub == "mcp_message":
                payload = {"mcp_response": await self._mcp(req.get("message") or {})}
            else:
                raise ValueError(f"непідтримуваний запит: {sub}")
            resp = {"subtype": "success", "request_id": rid, "response": payload}
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception("Claude control request")
            resp = {"subtype": "error", "request_id": rid, "error": str(e)}
        await self._send({"type": "control_response", "response": resp})

    async def _can_use(self, name: str, data: dict) -> dict:
        if await self._ask(*describe_tool(name, data)):
            return {"behavior": "allow", "updatedInput": data}
        return {"behavior": "deny", "message": "Користувач не дозволив цю дію."}

    async def _mcp(self, msg: dict) -> dict:
        method, mid = msg.get("method"), msg.get("id")
        base = {"jsonrpc": "2.0", "id": mid}
        if method == "initialize":
            version = (msg.get("params") or {}).get("protocolVersion", "2024-11-05")
            return {**base, "result": {
                "protocolVersion": version,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "host", "version": "1.0"},
            }}
        if method == "tools/list":
            return {**base, "result": {"tools": [_ROOT_TOOL]}}
        if method == "tools/call":
            params = msg.get("params") or {}
            if params.get("name") != "root_exec":
                return {**base, "error": {"code": -32602, "message": "Unknown tool"}}
            text, failed = await self._root_exec(params.get("arguments") or {})
            return {**base, "result": {"content": [{"type": "text", "text": text}], "isError": failed}}
        if mid is None:
            return {"jsonrpc": "2.0", "result": {}}
        return {**base, "error": {"code": -32601, "message": f"Method not found: {method}"}}

    async def _root_exec(self, args: dict) -> tuple[str, bool]:
        command = str(args.get("command") or "").strip()
        if not command:
            return "Порожня команда.", True
        off = "Root вимкнено. Попроси користувача натиснути кнопку «Root» і повторити."
        if not self._root_enabled():
            return off, True
        if not await self._ask("Команда від ROOT", str(args.get("reason") or ""), command):
            return "Користувач не дозволив цю команду.", True
        # Поки чекали на відповідь, root могли вимкнути.
        if not self._root_enabled():
            return off, True
        try:
            timeout = min(600, max(1, int(args.get("timeout_sec") or 120)))
        except (TypeError, ValueError):
            timeout = 120
        logger.warning("Claude root_exec: %s", command)
        proc = await asyncio.create_subprocess_exec(
            "/bin/bash", "-c", command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=str(PROJECT_DIR),
            env=_clean_env("/root", "root"),
            start_new_session=True,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            return f"Зупинено: команда не завершилась за {timeout} с.", True
        finally:
            if proc.returncode is None:
                _kill_group(proc)
        text = out.decode("utf-8", "replace")
        if len(text) > ROOT_OUTPUT_LIMIT:
            text = "…(початок обрізано)\n" + text[-ROOT_OUTPUT_LIMIT:]
        return f"exit code: {proc.returncode}\n{text}", proc.returncode != 0
