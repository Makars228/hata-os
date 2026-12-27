# -*- coding: utf-8 -*-
"""LAN IPv4 з hostname -I (простір імен хоста) з фільтром Docker/loopback."""
from __future__ import annotations

import re
import shutil
import socket
import subprocess
from pathlib import Path

_IPV4_RE = re.compile(r"^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$")

_AUTO_PREFERRED_PREFIXES: tuple[str, ...] = ("192.168.", "10.")


def _is_ignored_container_ip(ip: str) -> bool:
    # 127.* — loopback; 172.* — часто docker bridge у контейнерах.
    return ip.startswith("127.") or ip.startswith("172.")


def _parse_ipv4(addr: str) -> str | None:
    m = _IPV4_RE.match(addr.strip())
    if not m:
        return None
    octets = tuple(int(m.group(i)) for i in range(1, 5))
    if any(o > 255 for o in octets):
        return None
    return ".".join(str(o) for o in octets)


def pick_preferred_lan_ipv4(parsed_tokens: list[str | None]) -> str | None:
    """
    Усі валідні IPv4 з hostname -I, без 127.* і 172.* (docker).
    Пріоритет: 192.168.* та 10.*; далі решта придатних адрес.
    """
    ips = [p for p in parsed_tokens if p and not _is_ignored_container_ip(p)]
    if not ips:
        return None
    preferred = [p for p in ips if any(p.startswith(pref) for pref in _AUTO_PREFERRED_PREFIXES)]
    tail = [p for p in ips if p not in preferred]
    ordered = preferred + tail
    return ordered[0]


def _hostname_i_raw_on_host() -> str:
    """Вивід `hostname -I` у просторі імен хоста (не контейнера)."""
    in_container = Path("/.dockerenv").is_file()
    if in_container and shutil.which("docker") and Path("/var/run/docker.sock").exists():
        try:
            r = subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    "host",
                    "busybox",
                    "hostname",
                    "-I",
                ],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if r.returncode == 0:
                return (r.stdout or "").strip()
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            pass
    try:
        r = subprocess.run(
            ["hostname", "-I"],
            capture_output=True,
            text=True,
            timeout=8,
        )
        if r.returncode == 0:
            return (r.stdout or "").strip()
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        pass
    return ""


def lan_ipv4_192168_from_host() -> list[str]:
    """
    Усі IPv4 з `hostname -I` на хості, що починаються з 192.168. (порядок як у виводі).
    Для кнопки «Локальна адреса» в боті — без змінних у .env.
    """
    raw = _hostname_i_raw_on_host()
    if not raw:
        return []
    out: list[str] = []
    for tok in raw.split():
        p = _parse_ipv4(tok)
        if p and p.startswith("192.168."):
            out.append(p)
    return out


def lan_ipv4_hostname_i_first() -> str | None:
    """LAN IP для посилання на HataOS у локальній мережі."""
    raw = _hostname_i_raw_on_host()
    if not raw:
        return None
    parsed = [_parse_ipv4(t) for t in raw.split()]
    return pick_preferred_lan_ipv4(parsed)


def default_route_ipv4_socket() -> str | None:
    """IPv4 інтерфейсу до зовнішньої мережі (UDP connect). Loopback не підходить."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(0.5)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
    except OSError:
        return None
    if not ip or ip.startswith("127."):
        return None
    return ip


def _ip_addr_dump() -> str:
    try:
        r = subprocess.run(
            ["ip", "addr"],
            capture_output=True,
            text=True,
            timeout=8,
        )
        out = (r.stdout or "").strip()
        err = (r.stderr or "").strip()
        if r.returncode != 0 and err:
            return f"[код {r.returncode}] {err}\n{out}".strip()
        return out or err or "(ip addr: порожній вивід)"
    except FileNotFoundError:
        return "(команда ip не знайдена)"
    except subprocess.TimeoutExpired:
        return "(ip addr: таймаут)"
    except Exception as exc:
        return f"(ip addr: {type(exc).__name__}: {exc})"


def _socket_interfaces_dump() -> str:
    parts: list[str] = []
    try:
        names = socket.if_nameindex()
        parts.append("if_nameindex=" + ", ".join(f"{idx}:{name}" for idx, name in names))
    except Exception as exc:
        parts.append(f"if_nameindex_error={type(exc).__name__}: {exc}")
    try:
        host = socket.gethostname()
        infos = socket.getaddrinfo(host, None, socket.AF_INET)
        uniq = sorted({str(info[4][0]) for info in infos if info and len(info) >= 5})
        parts.append(f"hostname={host!r} getaddrinfo_ipv4={uniq!r}")
    except Exception as exc:
        parts.append(f"getaddrinfo_error={type(exc).__name__}: {exc}")
    return "\n".join(parts)


def detect_local_ipv4_with_diagnostic(
    fallback_host_ip: str | None = None,
) -> tuple[str | None, str]:
    """
    1) default-route через UDP connect до 8.8.8.8 (без передачі даних).
    2) hostname -I на хості: пріоритет 192.168.* / 10.*, ігноруємо 127.* / 172.*.
    3) fallback_host_ip (HOST_IP).
    4) Інакше — діагностика інтерфейсів + ip addr.
    """
    route_ip = default_route_ipv4_socket()
    if route_ip and not _is_ignored_container_ip(route_ip):
        return route_ip, ""

    raw = _hostname_i_raw_on_host()
    tokens = raw.split() if raw else []
    parsed_list = [_parse_ipv4(t) for t in tokens]
    chosen = pick_preferred_lan_ipv4(parsed_list)
    if chosen:
        return chosen, ""

    fb = _parse_ipv4((fallback_host_ip or "").strip())
    if fb and not fb.startswith("127."):
        return fb, ""

    parsed_set = {p for p in parsed_list if p}

    sock_diag = _socket_interfaces_dump()
    ipa = _ip_addr_dump()
    detail = (
        f"LAN IP не визначено. default_route_ipv4_socket={route_ip!r}; "
        f"hostname -I={raw!r}; "
        f"токени після парсингу={sorted(parsed_set)!r}; "
        f"fallback_host_ip={fallback_host_ip!r}.\n\n"
        f"--- socket interfaces ---\n{sock_diag}\n\n"
        f"--- ip addr ---\n{ipa}"
    )
    return None, detail


def detect_local_ipv4(fallback_host_ip: str | None = None) -> str | None:
    ip, _ = detect_local_ipv4_with_diagnostic(fallback_host_ip=fallback_host_ip)
    return ip


def resolve_local_access_url(
    *,
    port: int,
    fallback_host_ip: str | None = None,
) -> tuple[str | None, str]:
    ip, diagnostic = detect_local_ipv4_with_diagnostic(fallback_host_ip=fallback_host_ip)
    if not ip:
        return None, diagnostic
    return f"http://{ip}:{int(port)}", diagnostic


def resolve_local_access_url_with_source(
    *,
    port: int,
    fallback_host_ip: str | None = None,
) -> tuple[str | None, str, str]:
    """
    Повертає (url, diagnostic, ip_source), де ip_source:
    - "auto_route"      -> знайдено через UDP route (8.8.8.8)
    - "auto_hostname_i" -> знайдено через hostname -I / LAN-фільтр
    - "fallback_host_ip"-> використано HOST_IP
    - "none"            -> адресу не визначено
    """
    route_ip = default_route_ipv4_socket()
    if route_ip and not _is_ignored_container_ip(route_ip):
        return f"http://{route_ip}:{int(port)}", "", "auto_route"

    raw = _hostname_i_raw_on_host()
    tokens = raw.split() if raw else []
    parsed_list = [_parse_ipv4(t) for t in tokens]
    chosen = pick_preferred_lan_ipv4(parsed_list)
    if chosen:
        return f"http://{chosen}:{int(port)}", "", "auto_hostname_i"

    fb = _parse_ipv4((fallback_host_ip or "").strip())
    if fb and not fb.startswith("127."):
        return f"http://{fb}:{int(port)}", "", "fallback_host_ip"

    _none_url, diagnostic = resolve_local_access_url(
        port=port,
        fallback_host_ip=fallback_host_ip,
    )
    return None, diagnostic, "none"
