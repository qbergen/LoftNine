import asyncio
import contextlib
import logging
import os
import re
import tempfile
import time
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import config, geo, instagram, notify
from .db import DB
from .pipeline import Pipeline

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # its request lines would log lookups
log = logging.getLogger("cashdrop")
STATIC = Path(__file__).resolve().parent.parent / "static"


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    db = app.state.db = DB(config.DATA_DIR / "cashdrop.db")
    vapid = app.state.vapid = notify.load_vapid()
    app.state.pipeline = Pipeline(db, vapid)
    db.run("UPDATE drops SET status='failed', note='Interrupted by a restart.' WHERE status='analyzing'")
    if not db.one("SELECT 1 FROM users WHERE is_owner=1"):
        if config.OWNER_CODE and len(config.OWNER_CODE) < 12:
            raise RuntimeError("CASHDROP_OWNER_CODE must be at least 12 characters")
        code = db.add_user("Owner", is_owner=True, code=config.OWNER_CODE or None)
        if not config.OWNER_CODE:
            log.info("Your sign-in code (shown once): %s", code)
    watcher = None
    if instagram.configured():
        watcher = asyncio.create_task(app.state.pipeline.watch())
    else:
        log.info("Instagram isn't connected yet; videos can still be submitted by hand.")
    yield
    if watcher:
        watcher.cancel()


app = FastAPI(title="Cash Drop", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def me(authorization: str = Header("")) -> dict:
    user = app.state.db.user_by_code(authorization.removeprefix("Bearer "))
    if not user:
        raise HTTPException(401, "That code isn't valid.")
    return user


def owner(user: dict = Depends(me)) -> dict:
    if not user["is_owner"]:
        raise HTTPException(403, "Only the owner can do that.")
    return user


def view(drop: dict, user: dict) -> dict:
    out = {k: v for k, v in drop.items() if k not in ("media_id", "submitted_by", "area")}
    out["miles"] = None
    if drop["lat"] is not None and user["lat"] is not None:
        out["miles"] = round(geo.miles_between(user["lat"], user["lng"], drop["lat"], drop["lng"]), 1)
    return out


@app.get("/api/state")
def state(user: dict = Depends(me)):
    db = app.state.db
    accounts = db.all("SELECT * FROM accounts ORDER BY username")
    drops = db.all(
        "SELECT * FROM drops WHERE status NOT IN ('old','not_a_drop') AND (submitted_by IS NULL OR submitted_by=?) "
        "ORDER BY COALESCE(posted_at, detected_at) DESC LIMIT 30",
        user["id"],
    )
    return {
        "name": user["name"],
        "is_owner": bool(user["is_owner"]),
        "located_at": user["located_at"],
        "devices": db.one("SELECT COUNT(*) n FROM push_subs WHERE user_id=?", user["id"])["n"],
        "texts_available": notify.texts_configured(),
        "phone": user["phone"],
        "push_key": notify.public_key(app.state.vapid),
        "instagram_connected": instagram.configured(),
        "check_seconds": round(max(1, len(accounts)) * 3600 / config.IG_CALLS_PER_HOUR),
        "accounts": accounts,
        "people": db.all("SELECT id, name, is_owner FROM users ORDER BY id") if user["is_owner"] else [],
        "drops": [view(d, user) for d in drops],
        "now": time.time(),
    }


class Location(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


@app.put("/api/location")
def set_location(loc: Location, user: dict = Depends(me)):
    app.state.db.run("UPDATE users SET lat=?, lng=?, located_at=? WHERE id=?", loc.lat, loc.lng, time.time(), user["id"])
    return {"ok": True}


class Phone(BaseModel):
    phone: str = Field(max_length=30)


@app.put("/api/phone")
async def set_phone(body: Phone, user: dict = Depends(me)):
    if not notify.texts_configured():
        raise HTTPException(400, "Text messages aren't set up on this server yet.")
    digits = re.sub(r"[\s().-]", "", body.phone)
    if re.fullmatch(r"1?[2-9]\d{9}", digits):  # US and Canada without a country code
        digits = "+1" + digits[-10:]
    if not re.fullmatch(r"\+[1-9]\d{7,14}", digits):
        raise HTTPException(400, "Enter a full phone number, with the country code if you're outside the US.")
    ok = await notify.send_text(digits, {
        "title": "Cash Drop texts are on", "body": "Drops will arrive here. Reply STOP to end.", "url": "/"})
    if not ok:
        raise HTTPException(502, "The test text didn't go through. Check the number and try again.")
    app.state.db.run("UPDATE users SET phone=? WHERE id=?", digits, user["id"])
    return {"ok": True}


@app.delete("/api/phone")
def remove_phone(user: dict = Depends(me)):
    app.state.db.run("UPDATE users SET phone=NULL WHERE id=?", user["id"])
    return {"ok": True}


class PushKeys(BaseModel):
    p256dh: str = Field(max_length=200)
    auth: str = Field(max_length=100)


class PushSub(BaseModel):
    endpoint: str = Field(max_length=1000)
    keys: PushKeys


@app.post("/api/push")
def subscribe(sub: PushSub, user: dict = Depends(me)):
    if not notify.valid_endpoint(sub.endpoint):
        raise HTTPException(400, "This browser's push service isn't supported.")
    app.state.db.run(
        "INSERT OR REPLACE INTO push_subs(endpoint, user_id, p256dh, auth) VALUES(?,?,?,?)",
        sub.endpoint, user["id"], sub.keys.p256dh, sub.keys.auth,
    )
    return {"ok": True}


@app.post("/api/push/test")
async def test_push(user: dict = Depends(me)):
    sent = await notify.send(
        app.state.db, app.state.vapid, user["id"],
        {"title": "Cash Drop is on", "body": "This is how a drop alert will reach you.", "url": "/", "tag": "test"},
    )
    if not sent:
        raise HTTPException(502, "The test alert didn't go through. Turn alerts on again and retry.")
    return {"sent": sent}


class Account(BaseModel):
    username: str
    area: str = Field("", max_length=100)


@app.post("/api/accounts")
def add_account(account: Account, _: dict = Depends(owner)):
    username = account.username.strip().lstrip("@").lower()
    if not instagram.USERNAME.fullmatch(username):
        raise HTTPException(400, "That doesn't look like an Instagram username.")
    app.state.db.run(
        "INSERT INTO accounts(username, area) VALUES(?,?) ON CONFLICT(username) DO UPDATE SET area=excluded.area",
        username, account.area.strip(),
    )
    return {"ok": True}


@app.delete("/api/accounts/{username}")
def remove_account(username: str, _: dict = Depends(owner)):
    app.state.db.run("DELETE FROM accounts WHERE username=?", username)
    return {"ok": True}


class Person(BaseModel):
    name: str = Field(min_length=1, max_length=60)


@app.post("/api/people")
def invite(person: Person, _: dict = Depends(owner)):
    return {"code": app.state.db.add_user(person.name)}


@app.delete("/api/people/{user_id}")
def remove_person(user_id: int, _: dict = Depends(owner)):
    app.state.db.run("DELETE FROM users WHERE id=? AND is_owner=0", user_id)
    return {"ok": True}


@app.post("/api/drops")
async def submit(
    video: UploadFile = File(), caption: str = Form("", max_length=3000), area: str = Form("", max_length=100),
    user: dict = Depends(me),
):
    if (video.size or 0) > config.MAX_VIDEO_BYTES:
        raise HTTPException(413, "That video is too big (150 MB max).")
    fd, name = tempfile.mkstemp(prefix="cashdrop-")
    with os.fdopen(fd, "wb") as f:
        while chunk := await video.read(1 << 20):
            f.write(chunk)
    drop_id = app.state.db.add_drop(submitted_by=user["id"], caption=caption, area=area, status="analyzing")
    app.state.pipeline.start(drop_id, file=Path(name))
    return {"id": drop_id}


@app.get("/healthz")
def health():
    return {"ok": True}


@app.get("/sw.js")
def service_worker():
    return FileResponse(STATIC / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
