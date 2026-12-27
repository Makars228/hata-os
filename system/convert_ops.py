# -*- coding: utf-8 -*-
"""Тимчасова обробка файлів для конвертера: yt-dlp, ffmpeg, Pillow, doc/docx→pdf, zip."""
from __future__ import annotations

import logging
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

from config import TELEGRAM_UPLOAD_MAX_BYTES, YTDLP_VIDEO_QUALITIES

logger = logging.getLogger(__name__)

_SAFE_ZIP_MAX_UNCOMPRESSED = 400 * 1024 * 1024


def ensure_session_dir(base: Path) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    return base


def rm_tree(path: Path | None) -> None:
    if path and path.exists():
        shutil.rmtree(path, ignore_errors=True)


def _yt_dlp_base() -> list[str]:
    return [sys.executable, "-m", "yt_dlp"]


def _maybe_nice(argv: list[str], *, niceness: int) -> list[str]:
    """Знижує пріоритет CPU (POSIX), щоб не «вішати» ноутбук під час ffmpeg/yt-dlp."""
    if sys.platform == "win32" or niceness <= 0:
        return argv
    if not shutil.which("nice"):
        return argv
    return ["nice", "-n", str(niceness)] + argv


def _ffmpeg_exe() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise RuntimeError("Не знайдено ffmpeg у системі.")
    return exe


def ytdlp_quality_max_height(quality: str | None) -> int | None:
    """
    Макс. висота кадру для обраної якості (для ffmpeg scale, без апскейлу).
    None = без додаткового обмеження (режим Best або невідома мітка).
    """
    q = normalize_ytdlp_quality(quality or "Best")
    if q.lower() == "best":
        return None
    heights = {"144p": 144, "360p": 360, "480p": 480, "720p": 720, "1080p": 1080}
    return heights.get(q.lower())


def normalize_ytdlp_quality(quality: str | None) -> str:
    """Повертає один із YTDLP_VIDEO_QUALITIES (канонічний регістр для Best)."""
    q = (quality or "Best").strip()
    low = q.lower()
    for cand in YTDLP_VIDEO_QUALITIES:
        if cand.lower() == low:
            return cand
    return "Best"


def _yt_dlp_out_dir_signature(out_dir: Path) -> tuple[int, float]:
    """Сума розмірів файлів + max mtime у теці (включаючи .part) — для виявлення зависань."""
    if not out_dir.is_dir():
        return (0, 0.0)
    total = 0
    max_m = 0.0
    try:
        for p in out_dir.iterdir():
            if not p.is_file():
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            total += st.st_size
            max_m = max(max_m, st.st_mtime)
    except OSError:
        return (0, 0.0)
    return (total, max_m)


def _ytdlp_video_format_selector(quality_label: str) -> str:
    """Рядок -f для yt-dlp: обмеження висоти або найкраще доступне."""
    q = normalize_ytdlp_quality(quality_label)
    if q.lower() == "best":
        return "bv*+ba/b"
    heights = {"144p": 144, "360p": 360, "480p": 480, "720p": 720, "1080p": 1080}
    h = heights.get(q.lower())
    if h is None:
        return "bv*+ba/b"
    return f"bestvideo[height<={h}]+bestaudio/best[height<={h}]"


def yt_dlp_download(
    url: str,
    out_dir: Path,
    *,
    audio_mp3: bool,
    quality: str | None = "Best",
) -> Path:
    """Завантажує з YouTube/TikTok тощо. Потрібні ffmpeg та yt-dlp."""
    out_dir.mkdir(parents=True, exist_ok=True)
    out_tmpl = str(out_dir / "%(title).100B.%(ext)s")
    max_b = max(1, TELEGRAM_UPLOAD_MAX_BYTES - 512 * 1024)
    cmd = _yt_dlp_base() + [
        "--no-playlist",
        "--max-filesize",
        str(max_b),
        "--restrict-filenames",
        "-o",
        out_tmpl,
    ]
    fmt_sel = ""
    if audio_mp3:
        cmd += [
            "-x",
            "--audio-format",
            "mp3",
            "--audio-quality",
            "5",
        ]
    else:
        fmt_sel = _ytdlp_video_format_selector(quality or "Best")
        cmd += [
            "-f",
            fmt_sel,
            "--merge-output-format",
            "mp4",
        ]
    cmd.append(url)
    cmd = _maybe_nice(cmd, niceness=10)
    logger.info(
        "convert_ops: yt-dlp старт url=%s audio_mp3=%s format=%s",
        (url[:120] + "…") if len(url) > 120 else url,
        audio_mp3,
        fmt_sel or "audio-only",
    )
    stall_sec = 30
    max_total = 1800
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    t0 = time.monotonic()
    last_sig: tuple[int, float] = (-1, -1.0)
    last_change = time.monotonic()
    try:
        while proc.poll() is None:
            now = time.monotonic()
            if now - t0 > max_total:
                proc.kill()
                try:
                    proc.communicate(timeout=15)
                except Exception:
                    pass
                raise subprocess.TimeoutExpired(cmd, max_total, output=None)
            sig = _yt_dlp_out_dir_signature(out_dir)
            if sig != last_sig:
                last_sig = sig
                last_change = now
                logger.debug("convert_ops: yt-dlp прогрес sig=%s", sig)
            elif now - last_change > stall_sec:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=8)
                logger.error(
                    "convert_ops: yt-dlp зупинено через відсутність прогресу %s с (TikTok Timeout)",
                    stall_sec,
                )
                raise RuntimeError("TikTok Timeout")
            time.sleep(1.5)
        out, err = proc.communicate(timeout=60)
        if proc.returncode != 0:
            tail = ((err or "") + (out or "")).strip()[-1400:]
            logger.error("convert_ops: yt-dlp rc=%s %s", proc.returncode, tail)
            raise subprocess.CalledProcessError(proc.returncode, cmd, output=out, stderr=err)
    except RuntimeError:
        if proc.poll() is None:
            proc.kill()
            try:
                proc.communicate(timeout=8)
            except Exception:
                pass
        raise
    except BaseException:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except Exception:
                proc.kill()
        raise
    logger.info("convert_ops: yt-dlp завершено, шукаю вихідний файл у %s", out_dir)
    files = sorted(out_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
    for f in files:
        if f.is_file() and not f.name.startswith("."):
            try:
                sz = f.stat().st_size
            except OSError:
                sz = -1
            logger.info("convert_ops: yt-dlp файл %s (%s байт)", f.name, sz)
            return f
    raise FileNotFoundError("yt-dlp не створив файл")


def prune_stale_convert_sessions(
    base: Path | str | None = None,
    *,
    max_age_seconds: int = 86400,
) -> int:
    """
    Видаляє підтеки temp_convert/hataos старші за max_age_seconds (за замовчуванням 1 доба).
    Повертає кількість видалених тек.
    """
    from config import CONVERT_TEMP_DIR

    root = Path(CONVERT_TEMP_DIR if base is None else base).resolve()
    hataos = root / "hataos"
    if not hataos.is_dir():
        return 0
    import time as _time

    now = _time.time()
    removed = 0
    try:
        for child in hataos.iterdir():
            if not child.is_dir():
                continue
            try:
                if now - child.stat().st_mtime > max_age_seconds:
                    shutil.rmtree(child, ignore_errors=True)
                    removed += 1
            except OSError:
                continue
    except OSError:
        return removed
    return removed


def video_to_mp3(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    ff = _ffmpeg_exe()
    cmd = _maybe_nice(
        [
            ff,
            "-y",
            "-i",
            str(src),
            "-vn",
            "-acodec",
            "libmp3lame",
            "-b:a",
            "192k",
            str(dest),
        ],
        niceness=15,
    )
    subprocess.run(
        cmd,
        check=True,
        capture_output=True,
        text=True,
        timeout=600,
    )


def video_compress(src: Path, dest: Path) -> None:
    """Стиснення / нормалізація під сумісність із браузером (yuv420p + H.264 high + AAC)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    ff = _ffmpeg_exe()
    cmd = _maybe_nice(
        [
            ff,
            "-y",
            "-i",
            str(src),
            "-c:v",
            "libx264",
            "-profile:v",
            "high",
            "-pix_fmt",
            "yuv420p",
            "-preset",
            "medium",
            "-b:v",
            "900k",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            str(dest),
        ],
        niceness=15,
    )
    subprocess.run(
        cmd,
        check=True,
        capture_output=True,
        text=True,
        timeout=1200,
    )


def video_reencode_mp4_browser_safe(
    src: Path,
    dest: Path,
    *,
    max_video_height: int | None = None,
) -> None:
    """
    Примусове перекодування у MP4 з кодеками, які стабільно показують відео в браузері
    (чорний екран часто через нестандартний pix_fmt або профіль H.264).

    max_video_height: якщо задано (наприклад 360 для «360p»), масштаб лише вниз без апскейлу;
    подвійна страховка, якщо yt-dlp повернув вищу роздільність, ніж обрав користувач.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    ff = _ffmpeg_exe()
    vf_parts: list[str] = []
    if max_video_height is not None and max_video_height > 0:
        # Висота не більше H; для ih<H залишаємо ih (min у виразі ffmpeg)
        vf_parts.append(f"scale=-2:min(ih\\,{max_video_height})")
    vf_arg: list[str] = []
    if vf_parts:
        vf_arg = ["-vf", ",".join(vf_parts)]
    logger.info(
        "convert_ops: ffmpeg старт src=%s dest=%s max_h=%s vf=%s",
        src,
        dest,
        max_video_height,
        vf_parts or "(none)",
    )
    cmd = _maybe_nice(
        [
            ff,
            "-y",
            "-i",
            str(src),
            *vf_arg,
            "-c:v",
            "libx264",
            "-profile:v",
            "high",
            "-pix_fmt",
            "yuv420p",
            "-preset",
            "medium",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            str(dest),
        ],
        niceness=15,
    )
    try:
        subprocess.run(
            cmd,
            check=True,
            capture_output=True,
            text=True,
            timeout=3600,
        )
    except subprocess.CalledProcessError as exc:
        err_tail = ((exc.stderr or "") + (exc.stdout or ""))[-2000:]
        logger.error("convert_ops: ffmpeg помилка: %s", err_tail)
        raise
    try:
        dsz = dest.stat().st_size
    except OSError:
        dsz = -1
    logger.info("convert_ops: ffmpeg фініш dest=%s (%s байт)", dest.name, dsz)


def image_convert(src: Path, dest: Path, *, target: str) -> None:
    from PIL import Image

    target = target.lower()
    if target not in {"jpg", "png"}:
        raise ValueError("Лише jpg або png.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as im:
        if target == "jpg":
            rgb = im.convert("RGB")
            rgb.save(dest, format="JPEG", quality=88, optimize=True)
        else:
            if im.mode not in ("RGBA", "RGB"):
                im = im.convert("RGBA")
            im.save(dest, format="PNG", optimize=True)


def docx_to_pdf(src: Path, dest_dir: Path) -> Path:
    if src.suffix.lower() not in (".doc", ".docx"):
        raise ValueError("Підтримуються лише .doc та .docx")
    dest_dir.mkdir(parents=True, exist_ok=True)
    for exe in ("soffice", "libreoffice"):
        if not shutil.which(exe):
            continue
        subprocess.run(
            [
                exe,
                "--headless",
                "--convert-to",
                "pdf",
                "--outdir",
                str(dest_dir),
                str(src),
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=300,
        )
        pdf = dest_dir / (src.stem + ".pdf")
        if pdf.is_file():
            return pdf
    raise RuntimeError(
        "Не знайдено LibreOffice (soffice/libreoffice). Встанови пакет для docx→pdf."
    )


def make_zip(paths: list[Path], dest_zip: Path) -> None:
    dest_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in paths:
            if p.is_file():
                zf.write(p, arcname=p.name)


def safe_unzip(src_zip: Path, dest_dir: Path) -> list[Path]:
    """Розпаковує лише файли (ігнорує структуру папок), імена — тільки basename."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    out_files: list[Path] = []
    with zipfile.ZipFile(src_zip, "r") as zf:
        total = sum(i.file_size for i in zf.infolist())
        if total > _SAFE_ZIP_MAX_UNCOMPRESSED:
            raise ValueError("Архів занадто великий для безпечного розпакування.")
        for m in zf.infolist():
            if m.is_dir():
                continue
            base = Path(m.filename.replace("\\", "/")).name
            if not base or ".." in base:
                continue
            target = dest_dir / base
            with zf.open(m, "r") as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            out_files.append(target)
    return out_files


def file_size(p: Path) -> int:
    return p.stat().st_size if p.is_file() else 0
