"""Steam library background (hero) for the Fortnite shortcut, published with the site.

Picks the newest fortnite.gg Key-Art (https://fortnite.gg/assets?category=Key-Art) that is at
least MIN_WIDTH wide and whose title names no other Fortnite mode, upscales it 2x with the
kie.ai Image Upscaler (model kie/image-upscale) when it is narrower than the hero, crops it to
3840x1240 and writes:

    artwork/fortnite-hero.jpg    the background
    artwork/fortnite-hero.json   key art id/title and the file's sha256 (read by the PC's launch script)

State (data/key_art.json) remembers the newest asset id already looked at, so each key art is
examined once and the paid upscale runs only when a new one qualifies. Without KIE_API_KEY
nothing is published and the next run tries again.

Run: python -m scripts.key_art   (env KIE_API_KEY)
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
STATE_PATH = ROOT / "data" / "key_art.json"
OUT_DIR = ROOT / "artwork"
HERO_FILE = "fortnite-hero.jpg"
INFO_FILE = "fortnite-hero.json"

LIST_URL = "https://fortnite.gg/assets?infinite&category=Key-Art&page=1"
DETAIL_URL = "https://fortnite.gg/assets?detail={}"
KIE_CREATE = "https://api.kie.ai/api/v1/jobs/createTask"
KIE_RECORD = "https://api.kie.ai/api/v1/jobs/recordInfo"
USER_AGENT = "FortniteGameplayFeed/3.0 (GitHub Actions; library key art)"

MIN_WIDTH = 1920
HERO_W, HERO_H = 3840, 1240
CROP_ANCHOR_Y = 0.3   # 0 = top, 0.5 = centered; faces sit high and Steam covers the bottom
JPEG_QUALITY = 95
MAX_CANDIDATES = 15
OTHER_MODES = ("Reload", "LEGO", "Festival", "Rocket Racing", "Creative", "UEFN", "Save the World", "STW",
               "Ballistic", "OG", "Blitz", "Delulu", "Brick Life", "Runners")

log = logging.getLogger("key_art")


class KieError(RuntimeError):
    pass


def other_mode(title: str) -> str | None:
    """The other mode a key art title names (whole words, any case), if any."""
    for mode in OTHER_MODES:
        if re.search(rf"(?<![A-Za-z0-9]){re.escape(mode)}(?![A-Za-z0-9])", title, re.I):
            return mode
    return None


def crop_hero(image, anchor_y: float = CROP_ANCHOR_Y):
    """Scale to cover HERO_W x HERO_H (LANCZOS) and crop: centered across, anchor_y down."""
    from PIL import Image

    image = image.convert("RGB")
    scale = max(HERO_W / image.width, HERO_H / image.height)
    size = (max(HERO_W, round(image.width * scale)), max(HERO_H, round(image.height * scale)))
    if size != image.size:
        image = image.resize(size, Image.LANCZOS)
    left = (image.width - HERO_W) // 2
    top = round((image.height - HERO_H) * anchor_y)
    return image.crop((left, top, left + HERO_W, top + HERO_H))


def upscale(session, api_key: str, image_url: str, factor: int = 2, timeout_s: int = 600,
            sleep: Callable[[float], None] = time.sleep) -> str:
    """Run kie/image-upscale on a public image URL; returns the result image URL."""
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    body = {"model": "kie/image-upscale", "input": {"image_url": image_url, "upscale_factor": str(factor)}}
    created = session.post(KIE_CREATE, json=body, headers=headers, timeout=60).json()
    if created.get("code") != 200 or not (created.get("data") or {}).get("taskId"):
        raise KieError(f"createTask failed: {created.get('code')} {created.get('msg')}")
    task = created["data"]["taskId"]
    waited, delay = 0.0, 3.0
    while waited < timeout_s:
        sleep(delay)
        waited += delay
        delay = min(delay * 1.5, 15.0)
        record = session.get(KIE_RECORD, params={"taskId": task}, headers=headers, timeout=60).json()
        if record.get("code") != 200:
            raise KieError(f"recordInfo failed: {record.get('code')} {record.get('msg')}")
        data = record.get("data") or {}
        if data.get("state") == "success":
            result = data.get("response") or json.loads(data.get("resultJson") or "{}")
            urls = result.get("resultUrls") or []
            if not urls:
                raise KieError("task succeeded without a result URL")
            log.info("Upscaled in %ss (%s credits)", data.get("costTime"), data.get("creditsConsumed"))
            return urls[0]
        if data.get("state") == "fail":
            raise KieError(f"task failed: {data.get('failCode')} {data.get('failMsg')}")
    raise KieError(f"task {task} did not finish within {timeout_s}s")


def load_state() -> dict[str, Any]:
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def find_candidate(session, seen_id: int):
    """Newest qualifying key art above seen_id: (asset id, title, file URL, PIL image) or None,
    plus the newest asset id in the list."""
    from PIL import Image

    listing = session.get(LIST_URL, timeout=30)
    listing.raise_for_status()
    assets = sorted((a for a in listing.json().get("assets") or [] if a.get("id") and a.get("file")),
                    key=lambda a: int(a["id"]), reverse=True)
    newest = int(assets[0]["id"]) if assets else seen_id
    for asset in assets[:MAX_CANDIDATES]:
        asset_id = int(asset["id"])
        if asset_id <= seen_id:
            break
        time.sleep(0.5)
        detail = session.get(DETAIL_URL.format(asset_id), timeout=30)
        detail.raise_for_status()
        info = detail.json()
        title = str(info.get("title") or "").strip()
        mode = other_mode(title)
        if mode or info.get("is_premium"):
            log.info("Skip #%s %r: %s", asset_id, title, f"other mode ({mode})" if mode else "premium")
            continue
        url = next((f.get("full") or f.get("download") for f in info.get("files") or [] if f.get("full") or f.get("download")), None)
        if not url:
            continue
        resp = session.get(url, timeout=60)
        resp.raise_for_status()
        image = Image.open(io.BytesIO(resp.content))
        image.load()
        if image.width < MIN_WIDTH:
            log.info("Skip #%s %r: %dx%d is under %d px wide", asset_id, title, image.width, image.height, MIN_WIDTH)
            continue
        return (asset_id, title, url, image), newest
    return None, newest


def main(session=None) -> int:
    import requests
    from PIL import Image

    session = session or requests.Session()
    session.headers["User-Agent"] = USER_AGENT  # requests' default agent is refused by fortnite.gg
    state = load_state()
    seen_id = int(state.get("seen_id") or 0)
    candidate, newest = find_candidate(session, seen_id)
    if not candidate:
        log.info("No new qualifying key art (newest asset #%s, applied #%s)", newest, state.get("id"))
        if newest > seen_id:
            state["seen_id"] = newest
            write_state(state)
        return 0

    asset_id, title, url, image = candidate
    log.info("New key art #%s %r (%dx%d)", asset_id, title, image.width, image.height)
    upscaled = False
    if image.width < HERO_W:
        api_key = os.getenv("KIE_API_KEY", "").strip()
        if not api_key:
            log.warning("KIE_API_KEY is not set: key art #%s is not published; retried next run", asset_id)
            return 0
        result_url = upscale(session, api_key, url)
        resp = session.get(result_url, timeout=120)
        resp.raise_for_status()
        image = Image.open(io.BytesIO(resp.content))
        image.load()
        upscaled = True
        log.info("Upscaled image: %dx%d", image.width, image.height)

    hero = crop_hero(image)
    buffer = io.BytesIO()
    hero.save(buffer, "JPEG", quality=JPEG_QUALITY, subsampling=0, optimize=True)
    data = buffer.getvalue()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / HERO_FILE).write_bytes(data)
    info = {
        "id": asset_id,
        "title": title,
        "source": url,
        "file": HERO_FILE,
        "width": HERO_W,
        "height": HERO_H,
        "upscaled": upscaled,
        "sha256": hashlib.sha256(data).hexdigest(),
        "updated": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
    }
    (OUT_DIR / INFO_FILE).write_text(json.dumps(info, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    state.update(id=asset_id, title=title, seen_id=max(newest, asset_id))
    write_state(state)
    log.info("Published %s (%d KB)", HERO_FILE, len(data) // 1024)
    summary = os.getenv("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(f"- 라이브러리 배경: #{asset_id} {title}{' (2x 업스케일)' if upscaled else ''}\n")
    return 0


def write_state(state: dict[str, Any]) -> None:
    STATE_PATH.write_text(json.dumps(state, indent=1, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        sys.exit(main())
    except Exception as exc:  # the feed run goes on; the next run tries again
        log.error("Key art update failed: %s", exc)
        sys.exit(1)
