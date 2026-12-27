# -*- coding: utf-8 -*-
import asyncio
import os
import shlex
import shutil

from config import NEXTCLOUD_CONTAINER, NEXTCLOUD_ENABLED, NEXTCLOUD_HTML_PREFIX


def _map_host_nextcloud_path_to_container(path: str) -> str | None:
    host_prefix = NEXTCLOUD_HTML_PREFIX
    if not host_prefix or not path.startswith(host_prefix):
        return None
    tail = path[len(host_prefix) :].lstrip("/")
    return f"/var/www/html/{tail}"


async def sudo_copy(src: str, dst: str) -> tuple[bool, str]:
    print(f"[COPY] copy '{src}' \u2192 '{dst}'")
    try:
        os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
        # Файли локального Bot API часто 0640 root:101 — без o+r copy2 падає для не-root.
        # Від root chmod дозволяє прочитати та скопіювати (прапор --chmod-any у tdlib відсутній у aiogram:latest).
        try:
            await asyncio.to_thread(os.chmod, src, 0o666)
        except OSError as ch_exc:
            print(f"[COPY] chmod(0o666) джерела пропущено: {ch_exc}")
        await asyncio.to_thread(shutil.copy2, src, dst)
        os.chmod(dst, 0o644)
        if not NEXTCLOUD_ENABLED:
            return True, ""
        # Nextcloud бачить файл коректно, коли власник www-data (uid/gid 33).
        try:
            os.chown(dst, 33, 33)
        except PermissionError:
            mapped = _map_host_nextcloud_path_to_container(dst)
            if not mapped:
                raise
            mapped_q = shlex.quote(mapped)
            proc = await asyncio.create_subprocess_shell(
                f"docker exec {NEXTCLOUD_CONTAINER} chown 33:33 {mapped_q}",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _stdout, stderr = await proc.communicate()
            if proc.returncode != 0:
                err = stderr.decode(errors="replace").strip()
                raise PermissionError(f"docker exec chown failed: {err}")
        print("[COPY] OK (shutil.copy2 + chown 33:33)")
        return True, ""
    except Exception as copy_exc:
        err = f"{type(copy_exc).__name__}: {copy_exc}"
        print(f"[COPY] Помилка: {err}")
        if isinstance(copy_exc, PermissionError):
            print("[COPY] Permission denied: перевір user/UID:GID та права на /DATA у docker-compose")
        return False, err
