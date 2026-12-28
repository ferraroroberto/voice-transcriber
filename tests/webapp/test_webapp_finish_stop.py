"""Stop returns at once and alone: `/finish` wakes the preview worker out of
its sleep and never runs its own whisper pass beside a preview pass (#674)."""

from __future__ import annotations

import asyncio
import shutil
import time
from pathlib import Path

import httpx

from app.webapp.partial_worker import PartialWorker
from app.webapp.routers import sessions as sessions_router

# Far longer than the test may take: a finish that waits out the sleep fails.
SLEEP_S = 30.0
PROMPT_S = 1.0


class _Session:
    session_id = "take"

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def raw_path(self) -> Path:
        return self.folder / "raw.webm"


def _worker(tmp_path: Path, interval: float, transcribe) -> PartialWorker:
    async def _transcode(src: Path, dst: Path) -> None:
        shutil.copy(src, dst)

    session = _Session(tmp_path)
    session.raw_path().write_bytes(b"a" * 8192)
    return PartialWorker(session, interval, transcribe, _transcode)


def test_quiesce_does_not_wait_out_the_sleep(tmp_path):
    async def _transcribe(_wav: Path) -> str:
        return "preview"

    async def _run() -> float:
        worker = _worker(tmp_path, SLEEP_S, _transcribe)
        worker.start()
        worker.mark_dirty()
        await asyncio.sleep(0.05)  # the loop is now in its debounce sleep
        t0 = time.monotonic()
        await asyncio.wait_for(worker.quiesce(), timeout=SLEEP_S)
        return time.monotonic() - t0

    assert asyncio.run(_run()) < PROMPT_S


def test_quiesce_waits_for_the_pass_already_running(tmp_path):
    async def _run() -> tuple:
        running, release = asyncio.Event(), asyncio.Event()

        async def _transcribe(_wav: Path) -> str:
            running.set()
            await release.wait()
            return "preview"

        worker = _worker(tmp_path, 0.01, _transcribe)
        worker.start()
        worker.mark_dirty()
        await running.wait()
        quiesce = asyncio.create_task(worker.quiesce())
        await asyncio.sleep(0.05)
        waited = not quiesce.done()
        release.set()
        await quiesce
        return waited, worker.partial_text

    assert asyncio.run(_run()) == (True, "preview")


def test_stopped_pass_over_stale_audio_skips_whisper(tmp_path):
    calls = []

    async def _transcribe(wav: Path) -> str:
        calls.append(wav)
        return "preview"

    async def _run() -> None:
        worker = _worker(tmp_path, 0.01, _transcribe)

        async def _transcode(_src: Path, _dst: Path) -> None:
            with worker.session.raw_path().open("ab") as raw:
                raw.write(b"last chunk")
            worker.request_stop()

        worker.transcode = _transcode
        await worker._run_pass()

    asyncio.run(_run())
    assert calls == []


def test_a_finished_pass_leaves_no_partial_audio(tmp_path):
    async def _transcribe(_wav: Path) -> str:
        return "preview"

    async def _run() -> None:
        await _worker(tmp_path, 0.01, _transcribe)._run_pass()

    asyncio.run(_run())
    assert sorted(p.name for p in tmp_path.glob("partial*")) == []


def test_finish_does_not_block_on_the_worker_sleep(webapp_client, monkeypatch):
    _client, app, overrides = webapp_client
    monkeypatch.setattr(sessions_router, "transcode_to_wav",
                        lambda _src, dst, _rate: Path(dst).write_bytes(b"RIFFstub"))
    monkeypatch.setattr(sessions_router, "is_silent_wav", lambda *_a: (False, -20.0))
    overrides["transcription"].transcribe_file.return_value = "final"

    async def _run() -> tuple:
        # One event loop for every request, as under uvicorn, so the worker
        # task is really asleep when /finish arrives.
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as http:
            sid = (await http.post("/api/sessions", json={"language": "en"})).json()["session_id"]
            await http.post(f"/api/sessions/{sid}/chunk", content=b"audio-bytes")
            worker = app.state.partial_workers[sid]
            assert worker._task is not None
            await asyncio.sleep(0.1)
            t0 = time.monotonic()
            reply = await http.post(f"/api/sessions/{sid}/finish")
            return reply.json()["transcript"], time.monotonic() - t0, worker.interval_seconds

    transcript, elapsed, interval = asyncio.run(_run())
    assert transcript == "final"
    # The sleep /finish used to wait out is the whole preview interval.
    assert interval >= 2 * PROMPT_S
    assert elapsed < PROMPT_S
