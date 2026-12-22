# Cash Drop

Watches Instagram accounts that post cash drop videos, works out where each video was filmed, and
alerts your phone with the address, how far away it is, and how long ago it was posted.

It is private: only people you create a code for can sign in or get alerts.

## How it works

1. Every 20 seconds the server checks one watched account through Meta's official API.
2. A new video is downloaded and cut into up to 20 stills. Speech is transcribed if that is installed.
3. Claude reads signs, storefronts and landmarks, and looks places up on the map. The coordinates always
   come from the map lookup, never from the AI's memory.
4. Your phone gets the alert. If no exact place was found, the alert says so and gives the area.

Time from post to alert, by design: up to 20 seconds per watched account to notice it, about 10 to prepare the video,
and at most 70 for the AI. That fits in two minutes with one or two accounts. With more, either accept a
longer wait or raise `IG_CALLS_PER_HOUR` if Meta allows your app more.

## Set up

You need Python 3.11+ and ffmpeg, or Docker.

    cp .env.example .env        # then fill it in
    pip install -r requirements.txt
    pip install -r requirements-audio.txt   # optional: understands speech
    uvicorn app.main:app

Open http://localhost:8000 and sign in with the code printed in the terminal (or your `CASHDROP_OWNER_CODE`).

What goes in `.env`:

- **`ANTHROPIC_API_KEY`**: required, for the video analysis. The default model needs an account with
  Anthropic's standard 30-day data retention.
- **`TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM`**: for text message alerts. US numbers must be
  registered with the carriers through Twilio before texts are delivered reliably, so start that early.
  Each person adds their own number in the app. Without Twilio, the app offers free notifications instead.
- **`IG_USER_ID`, `IG_ACCESS_TOKEN`**: for automatic watching. You need your own Instagram Business or
  Creator account linked to a Facebook Page, and an app at developers.facebook.com with access to
  Business Discovery. Check Meta's Business Discovery page for the current permissions. Use a long-lived
  token; when it expires, the error shows beside each account in the app.
- **`GOOGLE_MAPS_API_KEY`**: strongly recommended, with Places API (New) enabled. Without it, lookups use
  OpenStreetMap, which knows fewer businesses.
- **`CASHDROP_DOWNLOADER`**: optional command that fetches a video when Instagram withholds it.

## Put it online

App notifications need an https address, and watching needs a server that is always running. Any host that runs a Dockerfile
works. Attach a persistent disk at `/data` (accounts, codes and alert keys live there), run exactly one
instance, and set `PUBLIC_URL` to the site's address.

If you use app notifications instead of texts, on iPhone: open the site in Safari, tap Share, then Add to Home Screen, open it from there and turn on
alerts. Android Chrome works directly.

## Limits

- Watched accounts must be public Business or Creator accounts. Personal accounts and Stories are not
  available through Meta's API.
- Meta leaves out the video when the poster has turned off reel downloads. Without a downloader, only the
  caption is analyzed; you can upload the video yourself under "Check a video yourself".
- Distance is a straight line from where your phone was the last time Cash Drop was open.
- The AI can be wrong. Anything short of a strong match is labelled that way in the alert.

## Tests

    pip install -r requirements-dev.txt && python -m pytest
