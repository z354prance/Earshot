"""Background job runner: one job at a time (transcriptions first, then
summaries), plus housekeeping."""
import logging
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import config, db, models, summarize, transcribe

log = logging.getLogger("earshot.worker")

_wake = threading.Event()


def rec_dir(rid: str) -> Path:
    return config.AUDIO_DIR / rid


def audio_path(rid: str) -> Path:
    return rec_dir(rid) / "audio.webm"


def wake() -> None:
    _wake.set()


def assemble(rid: str) -> Path:
    """Join uploaded chunks (or take the uploaded file) and remux to a seekable file."""
    d = rec_dir(rid)
    out = audio_path(rid)
    if out.exists():
        return out
    rec = db.get(rid)
    if rec["source"] == "upload":
        src = next(d.glob("upload.*"), None)
        if src is None:
            raise RuntimeError("Uploaded file is missing")
        # Keep the original; make an Opus copy the browser can play.
        cmd = ["ffmpeg", "-nostdin", "-y", "-loglevel", "error", "-i", str(src),
               "-vn", "-ac", "1", "-c:a", "libopus", "-b:a", "48k", str(out)]
    else:
        parts = sorted((d / "chunks").glob("*.part"))
        if not parts:
            raise RuntimeError("No audio was received for this recording")
        joined = d / "joined.webm"
        with open(joined, "wb") as f:
            for p in parts:
                with open(p, "rb") as src:
                    shutil.copyfileobj(src, f)
        # MediaRecorder output has no duration or cues; a remux fixes seeking.
        cmd = ["ffmpeg", "-nostdin", "-y", "-loglevel", "error", "-fflags", "+genpts",
               "-i", str(joined), "-vn", "-c:a", "copy", str(out)]
    res = subprocess.run(cmd, capture_output=True)
    if res.returncode != 0 or not out.exists():
        if rec["source"] != "upload":
            # Remux failed (truncated last chunk?): fall back to the raw join.
            (d / "joined.webm").rename(out)
        else:
            raise RuntimeError(f"Could not convert the upload: {res.stderr.decode(errors='replace')[-300:]}")
    if rec["source"] != "upload":
        (d / "joined.webm").unlink(missing_ok=True)
        shutil.rmtree(d / "chunks", ignore_errors=True)
    if rec["source"] == "upload":
        src.unlink(missing_ok=True)
    return out


def process(rid: str) -> None:
    rec = db.get(rid)
    if rec is None:
        return
    started = time.time()
    summarize.unload()  # never hold both models in RAM at once
    db.update(rid, status="processing", progress=0.0, stage="Preparing audio", error=None)

    last = {"t": 0.0}

    def progress(stage: str, frac: float) -> None:
        now = time.time()
        if now - last["t"] > 0.5 or frac >= 1.0:
            last["t"] = now
            db.update(rid, progress=round(frac, 3), stage=stage)

    try:
        path = assemble(rid)
        diarize = rec["kind"] == "meeting"
        result = transcribe.transcribe(str(path), diarize, progress, rec.get("num_speakers"))
        # Keep any speaker names already set (e.g. on a retry).
        old = rec.get("speakers") or {}
        speakers = result["speakers"]
        for sid, info in speakers.items():
            if sid in old and old[sid].get("name"):
                info["name"] = old[sid]["name"]
        text = " ".join(s["text"] for s in result["segments"])
        db.update(
            rid,
            status="ready",
            finished_at=time.time(),
            progress=1.0,
            stage=None,
            duration=result["duration"],
            segments=result["segments"],
            speakers=speakers,
            search_text=text,
            processing_secs=round(time.time() - started, 1),
        )
        log.info("Transcribed %s (%.0fs audio) in %.0fs", rid, result["duration"], time.time() - started)
        auto_summary(rec["parent_id"] or rid)
    except Exception as exc:  # noqa: BLE001
        log.exception("Transcription failed for %s", rid)
        db.update(rid, status="failed", stage=None, error=str(exc)[:500], finished_at=time.time())


def note_parts(root: dict) -> list[dict]:
    children = db.query("SELECT * FROM recordings WHERE parent_id = ? ORDER BY created_at", (root["id"],))
    return [root, *children]


def queue_summary(rid: str) -> None:
    db.update(rid, summary_status="queued", summary_stage=None, summary_error=None, summary_queued_at=time.time())
    wake()


def auto_summary(rid: str) -> None:
    """After a transcription finishes: summarize meetings when the setting is on."""
    root = db.get(rid)
    if root is None or root["kind"] != "meeting" or not summarize.enabled() or summarize.unsupported_reason():
        return
    if any(p["status"] != "ready" for p in note_parts(root)):
        return  # another part is still on its way; summarize once it lands
    if summarize.word_count(summarize.transcript_lines(root, note_parts(root))) < summarize.MIN_WORDS_AUTO:
        return
    queue_summary(rid)


def process_summary(rid: str) -> None:
    rec = db.get(rid)
    if rec is None:
        return
    transcribe.unload()  # free the speech models first: they're the big ones
    db.update(rid, summary_status="running", summary_stage="Starting", summary_error=None)
    last = {"t": 0.0}

    def progress(stage: str) -> None:
        now = time.time()
        if now - last["t"] > 0.5:
            last["t"] = now
            db.update(rid, summary_stage=stage)

    try:
        summary = summarize.summarize(rec, note_parts(rec), progress)
        if db.get(rid) is None:
            return  # deleted meanwhile
        if db.scalar("SELECT summary_status FROM recordings WHERE id = ?", (rid,)) == "queued":
            return  # asked to regenerate while this ran; the new run will replace it
        db.update(rid, summary=summary, summary_status="ready", summary_stage=None)
        log.info("Summarized %s in %.0fs (%d pass%s)", rid, summary["seconds"], summary["passes"],
                 "" if summary["passes"] == 1 else "es")
    except Exception as exc:  # noqa: BLE001
        log.exception("Summary failed for %s", rid)
        if db.scalar("SELECT summary_status FROM recordings WHERE id = ?", (rid,)) == "running":
            db.update(rid, summary_status="failed", summary_stage=None, summary_error=str(exc)[:500])


def finalize_stale() -> None:
    """Queue recordings whose browser tab went away without pressing Stop."""
    cutoff = time.time() - config.STALE_RECORDING_MINUTES * 60
    for rec in db.query(
        "SELECT * FROM recordings WHERE status = 'recording' AND COALESCE(last_chunk_at, created_at) < ?",
        (cutoff,),
    ):
        if rec["chunk_count"] > 0:
            log.info("Recording %s stopped sending audio; transcribing what arrived", rec["id"])
            db.update(rec["id"], status="queued")
        else:
            log.info("Recording %s never sent audio; removing it", rec["id"])
            shutil.rmtree(rec_dir(rec["id"]), ignore_errors=True)
            db.delete(rec["id"])


def audio_expires_at(rec: dict) -> float | None:
    if config.KEEP_AUDIO_HOURS <= 0 or rec.get("audio_deleted") or not rec.get("finished_at"):
        return None
    if rec["status"] not in ("ready", "failed"):
        return None
    return rec["finished_at"] + config.KEEP_AUDIO_HOURS * 3600


def prune_audio() -> None:
    """Delete audio once its transcript has been finished for KEEP_AUDIO_HOURS. Transcripts stay."""
    if config.KEEP_AUDIO_HOURS <= 0:
        return
    cutoff = time.time() - config.KEEP_AUDIO_HOURS * 3600
    for rec in db.query(
        "SELECT id FROM recordings WHERE status IN ('ready', 'failed') AND audio_deleted = 0 "
        "AND finished_at IS NOT NULL AND finished_at < ?",
        (cutoff,),
    ):
        shutil.rmtree(rec_dir(rec["id"]), ignore_errors=True)
        db.update(rec["id"], audio_deleted=1)
        log.info("Deleted audio for %s (transcript kept)", rec["id"])


def housekeeping() -> None:
    """Runs on its own, so audio is removed on time even during long jobs
    or while models are still downloading."""
    while True:
        try:
            finalize_stale()
            prune_audio()
        except Exception:  # noqa: BLE001
            log.exception("Housekeeping failed")
        time.sleep(60)


def next_job() -> str | None:
    return db.scalar("SELECT id FROM recordings WHERE status = 'queued' ORDER BY created_at LIMIT 1")


def next_summary() -> str | None:
    return db.scalar(
        "SELECT id FROM recordings WHERE summary_status = 'queued' ORDER BY summary_queued_at LIMIT 1"
    )


def run() -> None:
    # Anything mid-processing when the container stopped goes back in the queue.
    for rec in db.query("SELECT id FROM recordings WHERE status = 'processing'"):
        db.update(rec["id"], status="queued")
    for rec in db.query("SELECT id FROM recordings WHERE summary_status = 'running'"):
        db.update(rec["id"], summary_status="queued")
    models.wait_until_ready()
    last_job = time.time()
    while True:
        rid = next_job()
        if rid:
            process(rid)
            last_job = time.time()
            continue
        sid = next_summary()
        if sid:
            process_summary(sid)
            last_job = time.time()
            continue
        if time.time() - last_job > config.UNLOAD_AFTER_MINUTES * 60:
            transcribe.unload()
            summarize.unload()
        _wake.wait(timeout=30)
        _wake.clear()


def start() -> None:
    threading.Thread(target=run, name="worker", daemon=True).start()
    threading.Thread(target=housekeeping, name="housekeeping", daemon=True).start()
