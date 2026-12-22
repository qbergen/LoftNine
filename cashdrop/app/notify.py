"""Phone alerts through standard Web Push."""
import asyncio
import json
import logging
import time
from urllib.parse import urlsplit

from py_vapid import Vapid02
from py_vapid.utils import b64urlencode
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from pywebpush import WebPushException, webpush

from . import config, geo

log = logging.getLogger("cashdrop.notify")
# Only real push services, so a subscription can't point this server at other machines.
PUSH_HOSTS = ("fcm.googleapis.com", ".push.apple.com", ".push.services.mozilla.com", ".notify.windows.com")


def valid_endpoint(url: str) -> bool:
    parts = urlsplit(url)
    host = parts.hostname or ""
    return parts.scheme == "https" and any(
        host.endswith(h) if h.startswith(".") else host == h for h in PUSH_HOSTS
    )


def load_vapid() -> Vapid02:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    path = config.DATA_DIR / "vapid.pem"
    if path.exists():
        return Vapid02.from_file(str(path))
    v = Vapid02()
    v.generate_keys()
    v.save_key(str(path))
    path.chmod(0o600)
    return v


def public_key(v: Vapid02) -> str:
    return b64urlencode(v.public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint))


def ago(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds} sec ago"
    if seconds < 3600:
        return f"{seconds // 60} min ago"
    return f"{seconds // 3600} hr ago"


def message_for(drop: dict, user: dict, now: float) -> dict:
    distance = ""
    if drop["lat"] is not None and user["lat"] is not None:
        distance = f"{geo.miles_between(user['lat'], user['lng'], drop['lat'], drop['lng']):.1f} mi away"
    if drop["status"] == "located":
        title = "Cash drop" + (f": {distance}" if distance else "")
        where = drop["address"]
        if drop["place"] and not where.startswith(drop["place"]):
            where = f"{drop['place']}, {where}"
        lines = [where]
        if drop["confidence"] != "high":
            lines.append("Likely spot, not certain" if drop["confidence"] == "medium" else "Best guess, check the video")
        if drop["spot"]:
            lines.append(drop["spot"])
    else:
        title = "New cash drop, location not pinned"
        lines = [f"Around {drop['address']}" if drop["address"] else "Watch the video for clues"]
    source = f"@{drop['username']} " if drop["username"] else ""
    if drop["posted_at"]:
        lines.append(f"{source}posted {ago(now - drop['posted_at'])}")
    return {"title": title, "body": "\n".join(lines), "url": f"/?drop={drop['id']}", "tag": f"drop-{drop['id']}"}


async def send(db, vapid: Vapid02, user_id: int, message: dict) -> int:
    """Send to every device this person enabled. Returns how many accepted it."""
    subs = db.all("SELECT * FROM push_subs WHERE user_id=?", user_id)

    def push(sub) -> bool:
        try:
            webpush(
                {"endpoint": sub["endpoint"], "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}},
                json.dumps(message), vapid_private_key=vapid, vapid_claims={"sub": config.PUBLIC_URL},
                ttl=1800, headers={"Urgency": "high"}, timeout=10,
            )
            return True
        except WebPushException as e:
            if e.response is not None and e.response.status_code in (404, 410):
                db.run("DELETE FROM push_subs WHERE endpoint=?", sub["endpoint"])
            else:
                log.warning("push failed: %s", e)
        except Exception as e:
            log.warning("push failed: %r", e)
        return False

    return sum(await asyncio.gather(*(asyncio.to_thread(push, s) for s in subs)))


async def alert_drop(db, vapid, drop: dict) -> int:
    if drop["submitted_by"]:
        users = db.all("SELECT * FROM users WHERE id=?", drop["submitted_by"])
    else:
        users = db.all("SELECT * FROM users")
    now = time.time()
    return sum(await asyncio.gather(*(send(db, vapid, u["id"], message_for(drop, u, now)) for u in users)))
