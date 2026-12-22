"""Watching accounts through Meta's official Business Discovery API.

It only covers public Business/Creator accounts' posts and reels (not stories), and leaves out
the video link when the poster has turned off reel downloads.
"""
import re
from datetime import datetime

import httpx

from . import config

USERNAME = re.compile(r"[A-Za-z0-9._]{1,30}")
RATE_LIMIT_CODES = {4, 17, 32, 613}


class InstagramError(Exception):
    def __init__(self, message: str, rate_limited: bool = False):
        super().__init__(message)
        self.rate_limited = rate_limited


def configured() -> bool:
    return bool(config.IG_USER_ID and config.IG_ACCESS_TOKEN)


async def recent_posts(username: str) -> list[dict]:
    if not USERNAME.fullmatch(username):
        raise InstagramError("not a valid Instagram username")
    fields = (
        f"business_discovery.username({username})"
        "{media.limit(5){id,caption,media_type,media_url,permalink,timestamp}}"
    )
    try:
        async with httpx.AsyncClient(timeout=15) as http:
            r = await http.get(
                f"{config.IG_GRAPH_HOST}/{config.IG_GRAPH_VERSION}/{config.IG_USER_ID}",
                params={"fields": fields},
                headers={"Authorization": f"Bearer {config.IG_ACCESS_TOKEN}"},
            )
        body = r.json()
    except (httpx.HTTPError, ValueError) as e:
        raise InstagramError(f"could not reach Instagram ({type(e).__name__})") from e
    if "error" in body or r.status_code >= 400:
        err = body.get("error", {})
        raise InstagramError(
            err.get("message", f"Instagram returned {r.status_code}"),
            rate_limited=r.status_code == 429 or err.get("code") in RATE_LIMIT_CODES,
        )
    return [
        {
            "media_id": m["id"],
            "caption": m.get("caption", ""),
            "is_video": m.get("media_type") == "VIDEO",
            "media_url": m.get("media_url"),
            "permalink": m.get("permalink"),
            "posted_at": datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z").timestamp(),
        }
        for m in body.get("business_discovery", {}).get("media", {}).get("data", [])
    ]
