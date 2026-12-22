"""New post in, phone alert out."""
import asyncio
import logging
import tempfile
import time
from pathlib import Path

from . import config, instagram, locate, notify, video

log = logging.getLogger("cashdrop.pipeline")


class Pipeline:
    def __init__(self, db, vapid):
        self.db, self.vapid = db, vapid
        self._tasks: set[asyncio.Task] = set()
        self._slots = asyncio.Semaphore(3)

    def start(self, drop_id: int, media_url: str | None = None, file: Path | None = None) -> asyncio.Task:
        task = asyncio.create_task(self._process(drop_id, media_url, file))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _process(self, drop_id, media_url, file) -> None:
        drop = self.db.one("SELECT * FROM drops WHERE id=?", drop_id)
        try:
            async with self._slots:
                fields = await self._analyze(drop, media_url, file)
        except locate.LocateError as e:
            fields = {"status": "failed", "note": f"Couldn't analyze this one: {e}."}
        except Exception:
            log.exception("drop %s failed", drop_id)
            fields = {"status": "failed", "note": "Couldn't read this video."}
        finally:
            if file:
                file.unlink(missing_ok=True)
        drop = self.db.update_drop(drop_id, **fields)
        if drop["status"] == "not_a_drop":
            return
        # Even a failed analysis is worth an alert: the video is live and the clock is running.
        sent = await notify.alert_drop(self.db, self.vapid, drop)
        now = time.time()
        if sent:
            self.db.update_drop(drop_id, alerted_at=now)
        if drop["posted_at"]:
            log.info("drop %s: %s, %d alerts, %.0fs after posting", drop_id, drop["status"], sent, now - drop["posted_at"])

    async def _analyze(self, drop, media_url, file) -> dict:
        note = None
        with tempfile.TemporaryDirectory() as tmp:
            frames, speech = [], ""
            if media_url:
                file_path = Path(tmp) / "video"
                await video.download(media_url, file_path)
            else:
                file_path = file
                saved = Path(tmp) / "video.mp4"
                if not file and await video.download_with_tool(drop["permalink"] or "", saved):
                    file_path = saved
            if file_path:
                frames, speech = await asyncio.gather(
                    video.extract_frames(file_path, Path(tmp)), video.transcribe(file_path)
                )
            else:
                note = (
                    "Instagram didn't share this video file, so only the caption was checked. "
                    "Save or screen-record the video and submit it here for a full analysis."
                )
            answer = await locate.locate(frames, drop["caption"], speech, drop["area"])
        if frames and not answer.pop("is_cash_drop") and not drop["submitted_by"]:
            return {"status": "not_a_drop"}
        answer.pop("is_cash_drop", None)
        return {**answer, "status": "located" if answer["lat"] is not None else "unlocated", "note": note}

    # --- watching Instagram ---
    async def check_account(self, account: dict) -> None:
        name = account["username"]
        posts = await instagram.recent_posts(name)
        now = time.time()
        for post in posts:
            if not post["is_video"]:
                continue
            fresh = now - post["posted_at"] <= config.MAX_POST_AGE_SECONDS
            drop_id = self.db.add_drop(
                media_id=post["media_id"], username=name, permalink=post["permalink"], caption=post["caption"],
                area=account["area"], posted_at=post["posted_at"], status="analyzing" if fresh else "old",
            )
            if drop_id and fresh:
                self.start(drop_id, media_url=post["media_url"])

    async def watch(self) -> None:
        """Check one account per tick, least recently checked first, within the hourly call budget."""
        tick = 3600 / config.IG_CALLS_PER_HOUR
        while True:
            pause = tick
            account = self.db.one("SELECT * FROM accounts ORDER BY checked_at IS NOT NULL, checked_at LIMIT 1")
            if account:
                error = None
                try:
                    await self.check_account(account)
                except instagram.InstagramError as e:
                    error = str(e)
                    if e.rate_limited:
                        error, pause = "Instagram's rate limit was hit. Pausing for 5 minutes.", 300
                except Exception:
                    log.exception("checking @%s failed", account["username"])
                    error = "Something went wrong checking this account."
                self.db.run(
                    "UPDATE accounts SET checked_at=?, error=? WHERE username=?", time.time(), error, account["username"]
                )
            await asyncio.sleep(pause)
