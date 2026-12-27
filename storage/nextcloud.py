# -*- coding: utf-8 -*-
import asyncio
import io
import mimetypes
import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, UnidentifiedImageError

from config import (
    ADMIN_NAME,
    USER2_ID,
    NEXTCLOUD_CONTAINER,
    NEXTCLOUD_DOCKER_OCC_UID,
    NEXTCLOUD_ENABLED,
    NEXTCLOUD_HTML_PREFIX,
    NEXTCLOUD_OCC_USER,
    NEXTCLOUD_OCC_WWW_USER,
    NEXTCLOUD_TG_SAVE_DIR_USER2,
    NEXTCLOUD_TG_SAVE_DIR_ADMIN,
    NEXTCLOUD_TG_SCAN_PATH_USER2,
    NEXTCLOUD_TG_SCAN_PATH_ADMIN,
    NEXTCLOUD_USER_FILES_ROOT,
)
from storage.files import sudo_copy


_HTTP_STATUS_RE = re.compile(r"\b(401|403|404|500|502|503|504)\b")


@dataclass(frozen=True)
class StorageProfile:
    label: str
    save_dir: str
    scan_path: str


ADMIN_PROFILE = StorageProfile(
    label="Admin",
    save_dir=NEXTCLOUD_TG_SAVE_DIR_ADMIN,
    scan_path=NEXTCLOUD_TG_SCAN_PATH_ADMIN,
)
USER2_PROFILE = StorageProfile(
    label="User2",
    save_dir=NEXTCLOUD_TG_SAVE_DIR_USER2,
    scan_path=NEXTCLOUD_TG_SCAN_PATH_USER2,
)


def resolve_storage_profile(user: Any) -> StorageProfile:
    uid = getattr(user, "id", None)
    if USER2_ID and uid == USER2_ID:
        return USER2_PROFILE
    return ADMIN_PROFILE


def profile_from_label(label: str) -> StorageProfile:
    return USER2_PROFILE if (label or "").strip().lower() == "user2" else ADMIN_PROFILE


def _extract_http_status(text: str) -> str | None:
    m = _HTTP_STATUS_RE.search(text or "")
    return m.group(1) if m else None


def _log_failure(stage: str, err: str, *, source: str = "", target: str = "") -> None:
    status = _extract_http_status(err)
    prefix = f"[SAVE][{stage}]"
    if source or target:
        print(f"{prefix} source={source!r} target={target!r}")
    if status:
        print(f"{prefix} можливий HTTP-код помилки: {status}")
    print(f"{prefix} detail: {(err or '').strip() or '<empty>'}")


def _host_path_to_nextcloud_container_path(path: str) -> str | None:
    host_prefix = NEXTCLOUD_HTML_PREFIX
    if not host_prefix or not path.startswith(host_prefix):
        return None
    return "/var/www/html/" + path[len(host_prefix) :].lstrip("/")


async def sudo_chown_for_nextcloud_file(path: str) -> tuple[bool, str]:
    if not NEXTCLOUD_ENABLED:
        return True, ""
    try:
        os.chown(path, 33, 33)
        return True, ""
    except PermissionError:
        mapped = _host_path_to_nextcloud_container_path(path)
        if not mapped:
            return False, "Permission denied and path is outside Nextcloud datadir mapping"
        proc = await asyncio.create_subprocess_shell(
            f"docker exec {NEXTCLOUD_CONTAINER} chown {NEXTCLOUD_OCC_WWW_USER}:{NEXTCLOUD_OCC_WWW_USER} '{mapped}'",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        if proc.returncode == 0:
            return True, ""
        return False, stderr.decode(errors="replace").strip()
    except OSError as exc:
        return False, str(exc)


async def sudo_mkdir(path: str) -> tuple[bool, str]:
    try:
        await asyncio.to_thread(lambda: os.makedirs(path, exist_ok=True))
        return True, ""
    except OSError as exc:
        return False, str(exc)


async def sudo_chown_nextcloud_telegram_folder(path: str) -> tuple[bool, str]:
    if not NEXTCLOUD_ENABLED:
        return True, ""
    mapped = _host_path_to_nextcloud_container_path(path)
    if not mapped:
        return False, "Folder path is outside Nextcloud datadir mapping"
    proc = await asyncio.create_subprocess_shell(
        f"docker exec {NEXTCLOUD_CONTAINER} chown -R {NEXTCLOUD_OCC_WWW_USER}:{NEXTCLOUD_OCC_WWW_USER} '{mapped}'",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr = await proc.communicate()
    if proc.returncode == 0:
        return True, ""
    return False, stderr.decode(errors="replace").strip()


async def nextcloud_scan(scan_path: str) -> tuple[bool, str]:
    if not NEXTCLOUD_ENABLED:
        return True, ""
    print(f"[SCAN] occ files:scan --path={scan_path!r}...")

    def _run_one(cmd: str) -> str:
        return subprocess.check_output(
            cmd,
            shell=True,
            stderr=subprocess.STDOUT,
            timeout=300,
        ).decode("utf-8", errors="replace")

    cmds = [
        (
            f"docker exec -u {NEXTCLOUD_DOCKER_OCC_UID} {NEXTCLOUD_CONTAINER} "
            f'php occ files:scan --path="{scan_path}"'
        ),
    ]
    last_err = ""
    for cmd in cmds:
        try:
            print(f"[SCAN] run: {cmd}")
            out = await asyncio.to_thread(_run_one, cmd)
            tail = out.strip().splitlines()
            if tail:
                print("[SCAN] Вивід (останні рядки):\n" + "\n".join(tail[-12:]))
            print("[SCAN] Scan завершено")
            return True, ""
        except subprocess.CalledProcessError as e:
            last_err = e.output.decode("utf-8", errors="replace") if e.output else str(e)
            print(f"[SCAN] failed cmd: {cmd}")
    status_match = re.search(r"\b(401|403)\b", last_err)
    if status_match:
        print(f"[SCAN] Nextcloud повернув помилку доступу HTTP {status_match.group(1)}")
    print(f"[SCAN] Спроба scan не вдалась: {last_err}")
    return False, last_err


async def save_media_to_nextcloud(
    source_path: str, original_name: str, profile: StorageProfile
) -> bool:
    clean_name = re.sub(r"[^\w\s.\-]", "_", original_name).strip()
    target_path = os.path.join(profile.save_dir, clean_name)
    print(f"DEBUG: Спроба завантаження файлу {clean_name} у шлях {target_path}")

    print(f"Відправляю файл {source_path} в Nextcloud...")
    print(f"[SAVE] {source_path} \u2192 {target_path}")
    print(f"[SAVE] save_dir exists before mkdir: {os.path.isdir(profile.save_dir)}")
    print(
        "[SAVE] env paths: "
        f"NEXTCLOUD_USER_FILES_ROOT={NEXTCLOUD_USER_FILES_ROOT!r}; "
        f"profile.save_dir={profile.save_dir!r}"
    )
    if not os.path.isfile(source_path):
        _log_failure(
            "precheck",
            "Source file does not exist or is not a regular file",
            source=source_path,
            target=target_path,
        )
        return False
    ok, err = await sudo_mkdir(profile.save_dir)
    if not ok:
        _log_failure("mkdir", err, source=source_path, target=target_path)
        return False

    ok, err = await sudo_copy(source_path, target_path)
    if not ok:
        _log_failure("copy", err, source=source_path, target=target_path)
        return False

    ok, err = await sudo_chown_for_nextcloud_file(target_path)
    if not ok:
        _log_failure("chown-file", err, source=source_path, target=target_path)
        return False

    ok, err = await sudo_chown_nextcloud_telegram_folder(profile.save_dir)
    if not ok:
        _log_failure("chown-dir", err, source=source_path, target=target_path)

    ok, err = await nextcloud_scan(profile.scan_path)
    if not ok:
        _log_failure("scan", err, source=source_path, target=target_path)
        return False
    print(f"[SAVE] Успішно збережено в Nextcloud: {target_path}")
    return True


# ── Локальний провідник HataOS (datadirectory Nextcloud + occ files:scan) ───


def nc_root() -> Path:
    return Path(NEXTCLOUD_USER_FILES_ROOT).resolve()


def nc_data_resolve(rel: str | None) -> Path:
    """Відносний шлях від NEXTCLOUD_USER_FILES_ROOT; захист від виходу за межі."""
    r = (rel or "").strip().replace("\\", "/").lstrip("/")
    candidate = (nc_root() / r).resolve()
    try:
        candidate.relative_to(nc_root())
    except ValueError as exc:
        raise ValueError("Невірний шлях.") from exc
    return candidate


def nc_occ_scan(path: Path) -> None:
    if not NEXTCLOUD_ENABLED:
        return
    root = nc_root()
    rel = path.resolve().relative_to(root)
    suffix = str(rel).replace("\\", "/")
    # Корінь datadirectory → увесь простір користувача у Nextcloud (/<user>/files).
    if suffix in ("", "."):
        scan = f"/{NEXTCLOUD_OCC_USER}/files"
    else:
        scan = f"/{NEXTCLOUD_OCC_USER}/files/{suffix}".rstrip("/")
    cmd = (
        f"docker exec -u {NEXTCLOUD_DOCKER_OCC_UID} {NEXTCLOUD_CONTAINER} "
        f'php occ files:scan --path="{scan}"'
    )
    try:
        subprocess.check_output(cmd, shell=True, stderr=subprocess.STDOUT, timeout=240, text=True)
    except Exception:
        subprocess.check_output(
            f"docker exec -u {NEXTCLOUD_DOCKER_OCC_UID} {NEXTCLOUD_CONTAINER} php occ files:scan --all",
            shell=True,
            stderr=subprocess.STDOUT,
            timeout=480,
            text=True,
        )


def nc_chown_path(path: Path) -> None:
    if not NEXTCLOUD_ENABLED:
        return
    p = shlex.quote(str(path.resolve()))
    r = subprocess.run(
        f"sudo chown {NEXTCLOUD_OCC_WWW_USER}:{NEXTCLOUD_OCC_WWW_USER} {p}",
        shell=True,
        check=False,
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        err = (r.stderr or r.stdout or "").strip()
        print(f"[nc_chown_path] warning chown {path}: {err or r.returncode}")


_VIDEO_EXT = frozenset({".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v"})


def nc_quick_folders() -> list[dict[str, str]]:
    return [
        {"label": "Фільми", "path": f"{ADMIN_NAME}/Telegram/Movies"},
        {"label": "Серіали", "path": f"{ADMIN_NAME}/Telegram/Shows"},
        {"label": "Документи", "path": f"{ADMIN_NAME}/Telegram"},
    ]


def nc_list_dir(rel: str | None) -> dict[str, Any]:
    current = nc_data_resolve(rel)
    if not current.exists():
        raise FileNotFoundError("Папку не знайдено.")
    if not current.is_dir():
        raise NotADirectoryError("Шлях не є папкою.")
    items: list[dict[str, Any]] = []
    root = nc_root()
    for child in sorted(current.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
        rel_item = str(child.relative_to(root)).replace("\\", "/")
        mime, _ = mimetypes.guess_type(str(child))
        ext_l = child.suffix.lower()
        is_image = bool(mime and mime.startswith("image/"))
        is_video = (not child.is_dir()) and (
            (mime and mime.startswith("video/")) or ext_l in _VIDEO_EXT
        )
        items.append(
            {
                "name": child.name,
                "path": rel_item,
                "is_dir": child.is_dir(),
                "size": None if child.is_dir() else child.stat().st_size,
                "mime": mime,
                "is_image": is_image,
                "is_video": is_video,
            }
        )
    rel_current = str(current.relative_to(root)).replace("\\", "/")
    return {
        "current_path": rel_current,
        "items": items,
        "quick_folders": nc_quick_folders(),
    }


def nc_mkdir_rel(full_rel: str) -> None:
    r = (full_rel or "").strip().replace("\\", "/").lstrip("/")
    if not r:
        raise ValueError("Порожній шлях папки.")
    p = nc_data_resolve(r)
    if p.exists():
        raise FileExistsError("Папка вже існує.")
    p.mkdir(parents=True, exist_ok=False)
    nc_chown_path(p)
    nc_occ_scan(p)


def nc_delete_rel(rel: str) -> None:
    r = (rel or "").strip().replace("\\", "/").lstrip("/")
    if not r:
        raise ValueError("Не можна видалити корінь сховища.")
    node = nc_data_resolve(r)
    if not node.exists():
        raise FileNotFoundError("Файл або папку не знайдено.")
    parent = node.parent
    if node.is_dir():
        shutil.rmtree(node)
    else:
        node.unlink()
    nc_occ_scan(parent)


def _nc_dest_inside_src(src: Path, dst: Path) -> bool:
    """True, якщо dst знаходиться всередині дерева src (заборона copy/move теки в підшлях себе).

    Використовує pathlib.resolve() (зокрема до симлінків): типова захист від рекурсивного
    копіювання теки саму в себе або у вкладену теку з тим самим коренем.
    """
    try:
        dst.resolve().relative_to(src.resolve())
        return True
    except ValueError:
        return False


def nc_chown_tree(path: Path) -> None:
    """Рекурсивний chown для дерева після copytree (права Nextcloud www-data)."""
    if not NEXTCLOUD_ENABLED:
        return
    p = shlex.quote(str(path.resolve()))
    r = subprocess.run(
        f"sudo chown -R {NEXTCLOUD_OCC_WWW_USER}:{NEXTCLOUD_OCC_WWW_USER} {p}",
        shell=True,
        check=False,
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        err = (r.stderr or r.stdout or "").strip()
        print(f"[nc_chown_tree] warning chown -R {path}: {err or r.returncode}")


def nc_move_rel(rel_src: str, rel_dst: str) -> None:
    src = nc_data_resolve((rel_src or "").strip())
    dst = nc_data_resolve((rel_dst or "").strip())
    if not src.exists():
        raise FileNotFoundError("Джерело не знайдено.")
    if dst.exists():
        raise FileExistsError("Ціль вже існує.")
    if src.is_dir() and _nc_dest_inside_src(src, dst):
        raise ValueError("Тека призначення не може бути всередині переміщуваної теки.")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    nc_chown_path(dst)
    nc_occ_scan(dst.parent)
    if src.parent.resolve() != dst.parent.resolve():
        nc_occ_scan(src.parent)


def nc_copy_rel(rel_src: str, rel_dst: str) -> None:
    """Копія файлу або теки в межах datadirectory Nextcloud (локальний диск, не HTTP WebDAV)."""
    src = nc_data_resolve((rel_src or "").strip())
    dst = nc_data_resolve((rel_dst or "").strip())
    if not src.exists():
        raise FileNotFoundError("Джерело не знайдено.")
    if dst.exists():
        raise FileExistsError("Ціль вже існує.")
    if src.resolve() == dst.resolve():
        raise ValueError("Джерело і ціль збігаються.")
    if src.is_dir() and _nc_dest_inside_src(src, dst):
        raise ValueError("Тека призначення не може бути всередині копійованої теки.")
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_file():
        shutil.copy2(src, dst)
    else:
        shutil.copytree(src, dst, symlinks=False, dirs_exist_ok=False)
    nc_chown_tree(dst)
    nc_occ_scan(dst.parent)


_THUMB_MAX_SOURCE_BYTES = 45 * 1024 * 1024


def nc_thumbnail_jpeg(rel: str | None, *, max_px: int = 64) -> bytes:
    """Растрова мініатюра з локального файлу (як Preview у Nextcloud, але через Pillow)."""
    p = nc_data_resolve(rel)
    if not p.is_file():
        raise FileNotFoundError("Файл не знайдено.")
    if p.stat().st_size > _THUMB_MAX_SOURCE_BYTES:
        raise ValueError("Файл завеликий для мініатюри.")
    cap = max(32, min(int(max_px), 256))
    try:
        with Image.open(p) as im:
            im.load()
            im.thumbnail((cap, cap), Image.Resampling.LANCZOS)
            if im.mode in ("RGBA", "LA"):
                background = Image.new("RGB", im.size, (15, 23, 42))
                background.paste(im, mask=im.split()[-1])
                im_out = background
            elif im.mode == "P":
                im = im.convert("RGBA")
                background = Image.new("RGB", im.size, (15, 23, 42))
                background.paste(im, mask=im.split()[3] if im.mode == "RGBA" else None)
                im_out = background
            else:
                im_out = im.convert("RGB")
        buf = io.BytesIO()
        im_out.save(buf, format="JPEG", quality=82, optimize=True)
        return buf.getvalue()
    except UnidentifiedImageError as exc:
        raise ValueError("Формат не підходить для мініатюри.") from exc
