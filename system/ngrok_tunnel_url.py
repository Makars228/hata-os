# -*- coding: utf-8 -*-
"""Публічний HTTPS URL тимчасового тунелю Ngrok з локального API агента (у мережі Docker: http://ngrok:4040)."""
from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.request

logger = logging.getLogger(__name__)

NGROK_TUNNELS_API = (
    os.getenv("NGROK_LOCAL_API", "http://ngrok:4040/api/tunnels") or "http://ngrok:4040/api/tunnels"
).strip()


def fetch_ngrok_public_https_url() -> str | None:
    """Останній https public_url з GET /api/tunnels або None."""
    try:
        req = urllib.request.Request(NGROK_TUNNELS_API, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            raw = resp.read()
        data = json.loads(raw.decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as e:
        logger.debug("ngrok api %s: %s", NGROK_TUNNELS_API, e)
        return None
    tunnels = data.get("tunnels")
    if not isinstance(tunnels, list):
        return None
    https_urls: list[str] = []
    for t in tunnels:
        if not isinstance(t, dict):
            continue
        url = (t.get("public_url") or "").strip()
        if url.startswith("https://"):
            https_urls.append(url.rstrip("/"))
    return https_urls[-1] if https_urls else None


def wait_for_ngrok_public_url_sync(*, timeout_sec: float = 120.0, poll_sec: float = 2.0) -> str | None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        url = fetch_ngrok_public_https_url()
        if url:
            return url
        time.sleep(poll_sec)
    return None
