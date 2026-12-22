"""End-to-end tests. Instagram, Claude, the map and the push service are local stand-ins;
everything else (HTTP, ffmpeg, the Anthropic SDK, push encryption) is real."""
import base64
import json
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import http_ece
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi.testclient import TestClient

from app import config, geo, instagram, main, notify

OWNER = "owner-code-123456"
H = {"Authorization": f"Bearer {OWNER}"}
PLACE = {"name": "Krog Street Tunnel", "address": "1 Krog St NE, Atlanta, GA", "lat": 33.7537, "lng": -84.3637}
REPORT = {"is_cash_drop": True, "candidate_id": "P1", "area": "Atlanta", "confidence": "high",
          "exact_spot": "Behind the blue pillar", "clues": "The tunnel's murals."}


class World:
    """What the outside services say, and what they were sent."""

    def __init__(self, video: bytes):
        self.video, self.posts, self.ig_error = video, [], None
        self.report, self.ai_status, self.ai_delay = dict(REPORT), 200, 0
        self.ai_requests, self.pushes, self.texts, self.text_status = [], [], [], 201


@pytest.fixture(scope="session")
def video_bytes(tmp_path_factory):
    path = tmp_path_factory.mktemp("v") / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=6:size=360x640:rate=15",
                    "-pix_fmt", "yuv420p", str(path)], check=True)
    return path.read_bytes()


@pytest.fixture
def world(video_bytes, monkeypatch, tmp_path):
    w = World(video_bytes)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def reply(self, status, body, kind="application/json"):
            body = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path.startswith("/video"):
                return self.reply(200, w.video, "video/mp4")
            if w.ig_error:
                return self.reply(400, {"error": w.ig_error})
            self.reply(200, {"business_discovery": {"media": {"data": w.posts}}})

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path.startswith("/push"):
                w.pushes.append((dict(self.headers), body))
                return self.reply(201, b"")
            if self.path.endswith("/Messages.json"):
                w.texts.append((self.path, self.headers["Authorization"], parse_qs(body.decode())))
                return self.reply(w.text_status, {"code": 21211} if w.text_status >= 400 else {})
            time.sleep(w.ai_delay)
            req = json.loads(body)
            w.ai_requests.append(req)
            if w.ai_status != 200:
                return self.reply(w.ai_status, {"type": "error", "error": {"type": "x", "message": "no"}})
            looked_up = len(req["messages"]) > 1
            call = {"type": "tool_use", "id": f"t{len(w.ai_requests)}",
                    "name": "report_location" if looked_up else "find_place",
                    "input": w.report if looked_up else {"query": "Krog Street Tunnel, Atlanta"}}
            self.reply(200, {"id": "m", "type": "message", "role": "assistant", "model": req["model"],
                             "content": [call], "stop_reason": "tool_use", "stop_sequence": None,
                             "usage": {"input_tokens": 1, "output_tokens": 1}})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    w.url = f"http://127.0.0.1:{server.server_port}"

    async def find_place(query):
        return [PLACE]

    monkeypatch.setattr(geo, "find_place", find_place)
    monkeypatch.setattr(notify, "valid_endpoint", lambda url: url.startswith(w.url))
    monkeypatch.setenv("ANTHROPIC_BASE_URL", w.url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    for key, value in {"DATA_DIR": tmp_path, "OWNER_CODE": OWNER, "IG_GRAPH_HOST": w.url, "IG_USER_ID": "1",
                       "IG_ACCESS_TOKEN": "t", "IG_CALLS_PER_HOUR": 36000, "PUBLIC_URL": "https://x.test"}.items():
        monkeypatch.setattr(config, key, value)
    yield w
    server.shutdown()


@pytest.fixture
def app(world):
    with TestClient(main.app) as client:
        yield client


def post(world, media_id="1", age=30, **extra):
    ts = datetime.fromtimestamp(time.time() - age, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
    return {"id": media_id, "caption": "go find it", "media_type": "VIDEO", "media_url": world.url + "/video",
            "permalink": "https://www.instagram.com/reel/x/", "timestamp": ts, **extra}


def enable_push(world, client, headers=H, name="phone"):
    key, auth = ec.generate_private_key(ec.SECP256R1()), b"0123456789abcdef"
    b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
    pub = key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    r = client.post("/api/push", headers=headers, json={
        "endpoint": f"{world.url}/push/{name}", "keys": {"p256dh": b64(pub), "auth": b64(auth)}})
    assert r.status_code == 200
    return lambda body: json.loads(http_ece.decrypt(body, private_key=key, auth_secret=auth, version="aes128gcm"))


def wait_for(check, seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        if result := check():
            return result
        time.sleep(0.05)
    raise AssertionError("timed out")


def drops(client, headers=H):
    return client.get("/api/state", headers=headers).json()["drops"]


def finished(client):
    return wait_for(lambda: [d for d in drops(client) if d["status"] != "analyzing"])


def test_new_post_becomes_an_alert_with_address_distance_and_age(world, app):
    read = enable_push(world, app)
    app.put("/api/location", headers=H, json={"lat": 33.7490, "lng": -84.3880})
    world.posts = [post(world, age=70)]
    app.post("/api/accounts", headers=H, json={"username": "@Dropper", "area": "Atlanta, GA"})

    wait_for(lambda: world.pushes)
    alert = read(world.pushes[0][1])
    assert alert["title"] == "Cash drop: 1.4 mi away"
    assert "Krog Street Tunnel, 1 Krog St NE, Atlanta, GA" in alert["body"]
    assert "Behind the blue pillar" in alert["body"]
    assert "@dropper posted 1 min ago" in alert["body"]

    drop = finished(app)[0]
    assert (drop["status"], drop["lat"], drop["miles"]) == ("located", PLACE["lat"], 1.4)
    content = world.ai_requests[0]["messages"][0]["content"]
    assert sum(b["type"] == "image" for b in content) == 6
    assert "Atlanta, GA" in content[-1]["text"] and "go find it" in content[-1]["text"]
    time.sleep(0.6)  # several more checks see the same post
    assert len(world.pushes) == 1


@pytest.fixture
def twilio(world, monkeypatch):
    for key, value in {"TWILIO_HOST": world.url, "TWILIO_ACCOUNT_SID": "AC1", "TWILIO_AUTH_TOKEN": "s",
                       "TWILIO_FROM": "+15550001111"}.items():
        monkeypatch.setattr(config, key, value)


def test_drop_arrives_as_a_text(world, twilio, app):
    app.put("/api/location", headers=H, json={"lat": 33.7490, "lng": -84.3880})
    assert app.put("/api/phone", headers=H, json={"phone": "(404) 555-0123"}).status_code == 200
    assert "Reply STOP" in world.texts[0][2]["Body"][0]
    world.posts = [post(world, age=70)]
    app.post("/api/accounts", headers=H, json={"username": "dropper"})
    wait_for(lambda: len(world.texts) == 2)
    path, auth, form = world.texts[1]
    assert path == "/2010-04-01/Accounts/AC1/Messages.json"
    assert auth == "Basic " + base64.b64encode(b"AC1:s").decode()
    assert form["To"] == ["+14045550123"] and form["From"] == ["+15550001111"]
    body = form["Body"][0]
    assert body.startswith("Cash drop: 1.4 mi away\nKrog Street Tunnel, 1 Krog St NE")
    assert "posted 1 min ago" in body and body.endswith("https://x.test/?drop=1")
    app.delete("/api/phone", headers=H)
    assert app.get("/api/state", headers=H).json()["phone"] is None


def test_bad_or_unreachable_numbers_are_not_saved(world, twilio, app):
    assert app.put("/api/phone", headers=H, json={"phone": "12345"}).status_code == 400
    assert not world.texts
    world.text_status = 400
    assert app.put("/api/phone", headers=H, json={"phone": "4045550123"}).status_code == 502
    assert app.get("/api/state", headers=H).json()["phone"] is None


def test_old_posts_and_photos_do_not_alert(world, app):
    enable_push(world, app)
    world.posts = [post(world, "1", age=3600), post(world, "2", media_type="IMAGE")]
    app.post("/api/accounts", headers=H, json={"username": "dropper"})
    wait_for(lambda: app.get("/api/state", headers=H).json()["accounts"][0]["checked_at"])
    time.sleep(0.4)
    assert not world.pushes and not world.ai_requests and not drops(app)


def test_other_videos_from_the_account_do_not_alert(world, app):
    enable_push(world, app)
    world.report["is_cash_drop"] = False
    world.posts = [post(world)]
    app.post("/api/accounts", headers=H, json={"username": "dropper"})
    wait_for(lambda: len(world.ai_requests) == 2)
    time.sleep(0.4)
    assert not world.pushes and not drops(app)


def test_withheld_video_still_alerts_and_says_so(world, app):
    read = enable_push(world, app)
    world.report.update(candidate_id=None, area="Midtown Atlanta")
    p = post(world)
    del p["media_url"]
    world.posts = [p]
    app.post("/api/accounts", headers=H, json={"username": "dropper"})
    wait_for(lambda: world.pushes)
    alert = read(world.pushes[0][1])
    assert alert["title"] == "New cash drop, location not pinned"
    assert "Around Midtown Atlanta" in alert["body"]
    assert "didn't share this video" in finished(app)[0]["note"]


def test_withheld_video_uses_the_configured_downloader(world, app, monkeypatch, tmp_path):
    read = enable_push(world, app)
    source = tmp_path / "source.mp4"
    source.write_bytes(world.video)
    script = "import sys,shutil; assert sys.argv[1].endswith('/reel/x/'); shutil.copy(sys.argv[2], sys.argv[3])"
    monkeypatch.setattr(config, "DOWNLOADER", f'{sys.executable} -c "{script}" {{url}} {source} {{out}}')
    world.posts = [post(world, media_url=None)]
    app.post("/api/accounts", headers=H, json={"username": "dropper"})
    wait_for(lambda: world.pushes)
    assert "Krog Street Tunnel" in read(world.pushes[0][1])["body"]
    assert any(b["type"] == "image" for b in world.ai_requests[0]["messages"][0]["content"])


def test_invented_place_is_never_shown_as_located(world, app):
    world.report["candidate_id"] = "P99"
    app.post("/api/drops", headers=H, files={"video": world.video})
    drop = finished(app)[0]
    assert drop["status"] == "unlocated" and drop["lat"] is None


@pytest.mark.parametrize("setup, reason", [
    (lambda w, mp: setattr(w, "ai_status", 401), "key is missing or wrong"),
    (lambda w, mp: (setattr(w, "ai_delay", 1), mp.setattr(config, "AI_SECONDS", 0.3)), "ran out of time"),
])
def test_ai_failure_still_alerts(world, app, monkeypatch, setup, reason):
    read = enable_push(world, app)
    setup(world, monkeypatch)
    world.posts = [post(world)]
    app.post("/api/accounts", headers=H, json={"username": "dropper"})
    wait_for(lambda: world.pushes)
    assert "Watch the video" in read(world.pushes[0][1])["body"]
    assert reason in finished(app)[0]["note"]


def test_unreadable_upload_fails_cleanly(world, app):
    app.post("/api/drops", headers=H, files={"video": b"not a video"})
    assert finished(app)[0]["status"] == "failed"


def test_instagram_errors_are_shown(world, app):
    world.ig_error = {"message": "Invalid user id", "code": 110}
    app.post("/api/accounts", headers=H, json={"username": "nobody"})
    wait_for(lambda: app.get("/api/state", headers=H).json()["accounts"][0]["error"] == "Invalid user id")


def test_private_to_invited_people(world, app):
    assert app.get("/api/state").status_code == 401
    assert app.get("/api/state", headers={"Authorization": "Bearer nope"}).status_code == 401
    friend = {"Authorization": "Bearer " + app.post("/api/people", headers=H, json={"name": "Sam"}).json()["code"]}
    assert app.get("/api/state", headers=friend).json()["people"] == []
    for method, path in [("post", "/api/accounts"), ("post", "/api/people"), ("delete", "/api/people/1")]:
        kwargs = {"json": {"username": "a", "name": "a"}} if method == "post" else {}
        assert getattr(app, method)(path, headers=friend, **kwargs).status_code == 403

    # A video someone submits is theirs alone.
    enable_push(world, app, friend, "friend")
    app.post("/api/drops", headers=H, files={"video": world.video})
    finished(app)
    assert drops(app, friend) == [] and not world.pushes

    # Removing someone cuts off access and alerts.
    app.delete("/api/people/2", headers=H)
    assert app.get("/api/state", headers=friend).status_code == 401
    assert main.app.state.db.all("SELECT * FROM push_subs") == []


def test_input_checks():
    assert notify.valid_endpoint("https://web.push.apple.com/abc")
    assert notify.valid_endpoint("https://fcm.googleapis.com/fcm/send/x")
    assert not notify.valid_endpoint("https://evil.example/fcm.googleapis.com")
    assert not notify.valid_endpoint("https://fcm.googleapis.com.evil.example/")
    assert not notify.valid_endpoint("http://169.254.169.254/")
    assert not instagram.USERNAME.fullmatch("a){id}")
    assert abs(geo.miles_between(40.7128, -74.0060, 34.0522, -118.2437) - 2445) < 5
