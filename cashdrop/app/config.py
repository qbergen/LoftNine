import os
from pathlib import Path


def _load_dotenv() -> None:
    path = Path(__file__).resolve().parent.parent / ".env"
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            if value.strip():
                os.environ.setdefault(key.strip(), value.strip())


_load_dotenv()

DATA_DIR = Path(os.getenv("CASHDROP_DATA_DIR") or "./data")
PUBLIC_URL = (os.getenv("PUBLIC_URL") or "http://localhost:8000").rstrip("/")
OWNER_CODE = os.getenv("CASHDROP_OWNER_CODE") or ""

IG_USER_ID = os.getenv("IG_USER_ID") or ""
IG_ACCESS_TOKEN = os.getenv("IG_ACCESS_TOKEN") or ""
IG_GRAPH_VERSION = os.getenv("IG_GRAPH_VERSION") or "v23.0"
IG_GRAPH_HOST = os.getenv("IG_GRAPH_HOST") or "https://graph.facebook.com"
IG_CALLS_PER_HOUR = max(1, int(os.getenv("IG_CALLS_PER_HOUR") or 180))

# Optional command that saves a post's video when Instagram's API withholds it.
DOWNLOADER = os.getenv("CASHDROP_DOWNLOADER") or ""

GOOGLE_MAPS_API_KEY = os.getenv("GOOGLE_MAPS_API_KEY") or ""

# Text messages through Twilio. FROM is a phone number (+1...) or a Messaging Service ID (MG...).
TWILIO_HOST = os.getenv("TWILIO_HOST") or "https://api.twilio.com"
TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID") or ""
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN") or ""
TWILIO_FROM = os.getenv("TWILIO_FROM") or ""

MODEL = os.getenv("CASHDROP_MODEL") or "claude-opus-5-6"
EFFORT = os.getenv("CASHDROP_EFFORT") or "medium"
AI_SECONDS = float(os.getenv("CASHDROP_AI_SECONDS") or 70)

# A post older than this when first seen is history, not a live drop.
MAX_POST_AGE_SECONDS = 15 * 60
MAX_VIDEO_BYTES = 150 * 1024 * 1024
