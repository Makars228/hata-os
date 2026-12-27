# -*- coding: utf-8 -*-
import json
import os
import re
import shutil
import subprocess
import time
from html import unescape
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from config import (
    NEXTCLOUD_XBOX_SCAN_CMD,
    XBOX_REQUEST_HEADERS,
    XBOX_SAVE_DIR,
    XBOX_MEDIA_SUBSTR,
)

_XBOX_PAGE_PATTERNS = (
    XBOX_MEDIA_SUBSTR,
    "media.xbox.com/",
    "xboxplayers.com/",
)


def extract_xbox_page_url(text: str):
    for raw in text.split():
        u = raw.strip().rstrip(".,;)]>")
        ul = u.lower()
        if any(p in ul for p in _XBOX_PAGE_PATTERNS):
            if u.startswith(("http://", "https://")):
                return u
            if u.startswith("www."):
                return "https://" + u
    m = re.search(
        r"https?://[^\s]+(?:xbox\.com/play/media|media\.xbox\.com|xboxplayers\.com)[^\s]*",
        text,
        re.I,
    )
    return m.group(0).rstrip(".,;)]>") if m else None


def filename_ext(media_url: str, content_type: str) -> str:
    ul, ct = media_url.lower(), (content_type or "").lower()
    if "mp4" in ul or "video/mp4" in ct:
        return "mp4"
    if "png" in ul or "image/png" in ct:
        return "png"
    if "jpeg" in ul or "jpg" in ul or "image/jpeg" in ct:
        return "jpg"
    if "image/" in ct:
        return "jpg" if "jpeg" in ct else "png"
    if "images-eds-ssl.xboxlive.com" in ul or "xboxlive.com/image" in ul:
        return "png"
    return "mp4"


def _is_xbox_capture_cdn_url(url: str) -> bool:
    u = url.lower()
    return (
        "images-eds-ssl.xboxlive.com" in u
        or "gameclipscontent" in u
        or "xboxlive.com/image" in u
    )


def _is_branding_or_chrome_image_url(url: str) -> bool:
    """Логотипи UHF, іконки застосунку тощо — не скріншот зі сторінки media."""
    u = url.lower()
    return any(
        bad in u
        for bad in (
            "uhf.microsoft.com",
            "microsoft.com/images/microsoft",
            "assets.play.xbox.com",
            "playxbox/static",
            "apple-icon",
            "apple-touch-icon",
            "mem.gfx.ms",
            "favicon",
            "cloudgaming",
            "rw8tp2",
            "re1mmb8",
        )
    )


def _pick_best_meta_image(urls: list[str]) -> str | None:
    dedup = []
    seen = set()
    for raw in urls:
        u = normalize_media_url(raw)
        if not u or u in seen:
            continue
        seen.add(u)
        dedup.append(u)
    if not dedup:
        return None
    capture = [u for u in dedup if _is_xbox_capture_cdn_url(u)]
    pool = capture if capture else [u for u in dedup if not _is_branding_or_chrome_image_url(u)]
    if not pool:
        return None
    return max(pool, key=len)


def _html_urls_blob(html: str) -> str:
    """Розкладки з __PRELOADED_STATE__: \\u002F, \\/, &amp; — інакше .mp4 у JSON не знаходиться."""
    h = html
    h = h.replace("\\u002f", "/").replace("\\u002F", "/")
    h = h.replace("\\/", "/")
    return normalize_media_url(h)


def _gather_mp4_urls_from_text(text: str) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for m in re.finditer(
        r'https?://[^\s"\'<>]+?(?:\.mp4)(?:\?[^\s"\'<>]*)?',
        text,
        re.I,
    ):
        u = m.group(0).rstrip(".,;)]}>")
        u = normalize_media_url(u)
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def _video_sort_key(url: str) -> tuple:
    u = url.lower()
    tier = 0 if "gameclipscontent" in u else 1
    return (tier, -len(u))


def find_direct_media_url(html: str, page_url: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for prop in ("og:video:secure_url", "og:video:url", "og:video"):
        tag = soup.find("meta", attrs={"property": prop})
        if tag and tag.get("content"):
            return normalize_media_url(tag["content"].strip())

    def _iter_content_urls(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "contentUrl" and isinstance(v, str):
                    yield v
                else:
                    yield from _iter_content_urls(v)
        elif isinstance(node, list):
            for item in node:
                yield from _iter_content_urls(item)

    def _add_image_candidate(bucket: list, url: str):
        u = normalize_media_url(url)
        if not u.startswith(("http://", "https://")):
            return
        if _is_branding_or_chrome_image_url(u):
            return
        bucket.append(u)

    video_candidates: list[str] = []
    seen_video: set[str] = set()
    image_candidates = []

    def _add_video(url: str):
        u = normalize_media_url(url)
        if not u.lower().startswith(("http://", "https://")):
            return
        if ".mp4" not in u.lower():
            return
        if u not in seen_video:
            seen_video.add(u)
            video_candidates.append(u)

    for u in _gather_mp4_urls_from_text(_html_urls_blob(html)):
        _add_video(u)

    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
            for url in _iter_content_urls(data):
                ul = url.lower()
                if ".mp4" in ul or "video" in ul:
                    _add_video(url)
                elif any(ext in ul for ext in (".png", ".jpg", ".jpeg", ".webp")):
                    _add_image_candidate(image_candidates, url)
        except Exception:
            continue

    links = re.findall(r'https://[^\s"\'<>]+[^\s"\'<>]*', html)
    for link in links:
        ll = link.lower()
        if ".mp4" in ll:
            _add_video(link)
        elif any(ext in ll for ext in (".png", ".jpg", ".jpeg", ".webp")):
            _add_image_candidate(image_candidates, link)

    # Відео: og:image часто лише перший кадр (images-eds) — тому спочатку .mp4 зі сторінки.
    if video_candidates:
        video_candidates.sort(key=_video_sort_key)
        return video_candidates[0]

    meta_image_urls: list[str] = []
    for prop in ("og:image", "twitter:image"):
        for tag in soup.find_all("meta", attrs={"property": prop}):
            c = tag.get("content")
            if c:
                meta_image_urls.append(c.strip())
    best_meta = _pick_best_meta_image(meta_image_urls)
    if best_meta:
        return best_meta

    if image_candidates:
        image_candidates.sort(
            key=lambda u: (0 if _is_xbox_capture_cdn_url(u) else 1, -len(u))
        )
        return image_candidates[0]

    raise RuntimeError(
        "Не знайдено прямого посилання. Xbox міг змінити дизайн сторінки."
    )


def normalize_media_url(url: str) -> str:
    """
    Meta/JSON часто містять &amp; у query — без розкодування CDN (SAS) дає 403.
    """
    return unescape((url or "").strip())


def sanitize_xbox_media_url(url: str) -> str:
    """
    Інколи в кінці query з'являється зайвий \\ або %5C (копіпаст / екранування) —
    ламає __gda__ / sig і дає 403 на gameclips CDN.
    """
    u = normalize_media_url(url)
    if "xboxlive.com" not in u.lower():
        return u
    while True:
        t = u.rstrip()
        if t.endswith("\\"):
            u = t[:-1]
            continue
        if len(t) >= 3 and t.lower().endswith("%5c"):
            u = t[:-3]
            continue
        return t


def _cdn_download_headers(page_url: str, media_url: str, referer: str) -> dict:
    ref_parsed = urlparse(referer)
    origin = f"{ref_parsed.scheme}://{ref_parsed.netloc}"
    ua = XBOX_REQUEST_HEADERS.get(
        "User-Agent",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    )
    lang = XBOX_REQUEST_HEADERS.get("Accept-Language", "en-US,en;q=0.9")
    h = {
        "User-Agent": ua,
        "Accept": "*/*",
        "Accept-Language": lang,
        "Referer": referer,
        "Origin": origin,
    }
    if "gameclipscontent" in media_url.lower():
        h["Sec-Fetch-Dest"] = "video"
        h["Sec-Fetch-Mode"] = "no-cors"
        h["Sec-Fetch-Site"] = "cross-site"
    return h


def _download_media_with_referer_retries(
    session: requests.Session,
    media_url: str,
    page_url: str,
) -> requests.Response:
    parsed = urlparse(page_url)
    base = f"{parsed.scheme}://{parsed.netloc}/"
    referers = [
        page_url,
        base,
        "https://www.xbox.com/",
        "https://www.xbox.com/play/",
    ]
    seen: set[str] = set()
    ordered = []
    for ref in referers:
        if ref not in seen:
            seen.add(ref)
            ordered.append(ref)

    last_err: requests.Response | None = None
    for ref in ordered:
        headers = _cdn_download_headers(page_url, media_url, ref)
        resp = session.get(media_url, headers=headers, stream=True, timeout=600)
        if resp.status_code == 200:
            return resp
        resp.close()
        last_err = resp
    if last_err is not None:
        last_err.raise_for_status()
    raise RuntimeError("Не вдалося завантажити медіа (немає відповіді CDN).")


def xbox_download_pipeline(page_url: str) -> str:
    session = requests.Session()
    session.headers.update(dict(XBOX_REQUEST_HEADERS))
    r = session.get(page_url, timeout=90)
    r.raise_for_status()
    media_url = sanitize_xbox_media_url(find_direct_media_url(r.text, page_url))
    if not media_url.lower().startswith(("http://", "https://")):
        raise RuntimeError(f"Некоректне посилання на медіа: {media_url!r}")

    r2 = _download_media_with_referer_retries(session, media_url, page_url)
    ext = filename_ext(media_url, r2.headers.get("content-type", ""))
    ts = int(time.time())
    tmp = f"/tmp/xbox_{ts}.{ext}"
    final = os.path.join(XBOX_SAVE_DIR, f"xbox_{ts}.{ext}")
    with open(tmp, "wb") as f:
        for chunk in r2.iter_content(chunk_size=65536):
            if chunk:
                f.write(chunk)
    try:
        os.makedirs(XBOX_SAVE_DIR, mode=0o777, exist_ok=True)
        shutil.move(tmp, final)
        os.chmod(final, 0o777)
    except OSError as e:
        raise RuntimeError(f"Помилка збереження файлу в Nextcloud: {e}") from e
    if not NEXTCLOUD_XBOX_SCAN_CMD:
        return final
    try:
        subprocess.check_output(
            NEXTCLOUD_XBOX_SCAN_CMD,
            shell=True,
            stderr=subprocess.STDOUT,
            timeout=300,
        )
    except subprocess.CalledProcessError as e:
        err = e.output.decode("utf-8", errors="replace") if e.output else str(e)
        raise RuntimeError(
            f"Файл збережено ({final}), але помилка Nextcloud scan: {err}"
        ) from e
    return final
