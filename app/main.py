"""Earshot web server: API + static web app."""
import base64
import logging
import os
import re
import secrets
import shutil
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, db, models, worker

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("earshot")

STATIC = Path(__file__).parent / "static"
MAX_CHUNK_BYTES = 20 * 1024 * 1024
ID_RE = re.compile(r"^[a-f0-9]{32}$")

@asynccontextmanager
async def lifespan(_app):
    config.AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    db.init()
    models.start_background_download()
    worker.start()
    log.info("Earshot started: data=%s threads=%s", config.DATA_DIR, config.THREADS)
    yield


app = FastAPI(title="Earshot", docs_url=None, redoc_url=None, lifespan=lifespan)

AUTH_USER = os.environ.get("AUTH_USER", "")
AUTH_PASSWORD = os.environ.get("AUTH_PASSWORD", "")


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    """Optional HTTP basic auth, on when AUTH_PASSWORD is set."""
    if AUTH_PASSWORD and request.url.path != "/healthz":
        header = request.headers.get("authorization", "")
        ok = False
        if header.startswith("Basic "):
            try:
                user, _, pw = base64.b64decode(header[6:]).decode().partition(":")
                ok = secrets.compare_digest(user, AUTH_USER or user) and secrets.compare_digest(pw, AUTH_PASSWORD)
            except Exception:  # noqa: BLE001
                ok = False
        if not ok:
            return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="Earshot"'})
    return await call_next(request)


# ---------- helpers ----------

def _get(rid: str) -> dict:
    if not ID_RE.match(rid):
        raise HTTPException(404, "Not found")
    rec = db.get(rid)
    if rec is None:
        raise HTTPException(404, "Not found")
    return rec


def _summary(rec: dict) -> dict:
    segs = rec["segments"]
    snippet = ""
    if segs:
        first = segs[0]
        if rec["kind"] == "meeting":
            name = _speaker_name(rec, first["speaker"])
            snippet = f'{name}: “{first["text"]}”'
        else:
            snippet = " ".join(s["text"] for s in segs)
    return {
        "id": rec["id"],
        "title": rec["title"],
        "kind": rec["kind"],
        "source": rec["source"],
        "status": rec["status"],
        "progress": rec["progress"],
        "stage": rec["stage"],
        "error": rec["error"],
        "created_at": rec["created_at"],
        "duration": rec["duration"],
        "speaker_count": len(rec["speakers"]) if rec["kind"] == "meeting" else None,
        "snippet": snippet[:300],
        "processing_secs": rec["processing_secs"],
        "part_count": 1 + (db.scalar("SELECT COUNT(*) FROM recordings WHERE parent_id = ?", (rec["id"],)) or 0),
    }


def _speaker_name(rec: dict, sid: str) -> str:
    info = rec["speakers"].get(sid) or {}
    if info.get("name"):
        return info["name"]
    try:
        if sid == "me":
            return "Me"
        return f"Speaker {int(sid.split('_')[1]) + 1}"
    except (IndexError, ValueError):
        return "Speaker"


def _parts(rec: dict) -> list[dict]:
    """The note itself plus any dictations appended to it, oldest first."""
    children = db.query("SELECT * FROM recordings WHERE parent_id = ? ORDER BY created_at", (rec["id"],))
    return [rec, *children]


def _full(rec: dict) -> dict:
    parts = []
    for p in _parts(rec):
        parts.append({
            "id": p["id"],
            "created_at": p["created_at"],
            "status": p["status"],
            "progress": p["progress"],
            "stage": p["stage"],
            "error": p["error"],
            "duration": p["duration"],
            "has_audio": not p["audio_deleted"] and worker.audio_path(p["id"]).exists(),
            "segments": p["segments"],
        })
    out = _summary(rec)
    out.update(
        speakers=rec["speakers"],
        consent_at=rec["consent_at"],
        num_speakers=rec["num_speakers"],
        parts=parts,
        upload_name=rec["upload_name"],
    )
    return out


def _queue_position(rid: str) -> int | None:
    rows = db.query("SELECT id FROM recordings WHERE status = 'queued' ORDER BY created_at")
    for i, r in enumerate(rows):
        if r["id"] == rid:
            return i + 1
    return None


# ---------- API ----------

@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/api/status")
def status():
    def size(p: Path) -> int:
        return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.exists() else 0

    return {
        "models": models.state,
        "model_name": config.ASR_MODEL,
        "threads": config.THREADS,
        "decoding": config.DECODING,
        "keep_audio_days": config.KEEP_AUDIO_DAYS,
        "diarization_threshold": config.DIARIZATION_THRESHOLD,
        "auth": bool(AUTH_PASSWORD),
        "queued": db.scalar("SELECT COUNT(*) FROM recordings WHERE status = 'queued'"),
        "processing": db.scalar("SELECT COUNT(*) FROM recordings WHERE status = 'processing'"),
        "storage_bytes": size(config.AUDIO_DIR) + (config.DB_PATH.stat().st_size if config.DB_PATH.exists() else 0),
        "model_bytes": size(config.MODELS_DIR),
    }


@app.get("/api/recordings")
def list_recordings(kind: str = "", q: str = "", limit: int = 200):
    sql = "SELECT * FROM recordings WHERE parent_id IS NULL"
    args: list = []
    if kind in ("meeting", "dictation"):
        sql += " AND kind = ?"
        args.append(kind)
    if q.strip():
        like = f"%{q.strip()}%"
        sql += (" AND (title LIKE ? OR search_text LIKE ? OR id IN "
                "(SELECT parent_id FROM recordings WHERE parent_id IS NOT NULL AND search_text LIKE ?))")
        args += [like, like, like]
    sql += " ORDER BY created_at DESC LIMIT ?"
    args.append(max(1, min(limit, 1000)))
    return [_summary(r) for r in db.query(sql, args)]


class NewRecording(BaseModel):
    title: str = ""
    kind: str = "meeting"
    source: str = "tab"
    consent: bool = False
    parent_id: str | None = None
    num_speakers: int | None = None


def _speakers_arg(n) -> int | None:
    try:
        n = int(n)
    except (TypeError, ValueError):
        return None
    return n if 1 <= n <= 20 else None


def _default_title(kind: str) -> str:
    now = datetime.now()
    label = "Meeting" if kind == "meeting" else "Dictation"
    return f"{label} — {now.strftime('%b')} {now.day}, {now.strftime('%I:%M %p').lstrip('0')}"


@app.post("/api/recordings")
def create_recording(body: NewRecording):
    kind = body.kind if body.kind in ("meeting", "dictation") else "meeting"
    source = body.source if body.source in ("tab", "mic") else "mic"
    parent = None
    if body.parent_id:
        parent = _get(body.parent_id)
        if parent["parent_id"]:
            parent = _get(parent["parent_id"])
    rid = uuid.uuid4().hex
    (worker.rec_dir(rid) / "chunks").mkdir(parents=True, exist_ok=True)
    rec = db.create(
        id=rid,
        title=(body.title.strip() or (parent["title"] if parent else _default_title(kind)))[:200],
        kind=kind,
        source=source,
        status="recording",
        consent_at=time.time() if body.consent else None,
        parent_id=parent["id"] if parent else None,
        num_speakers=_speakers_arg(body.num_speakers),
    )
    return {"id": rec["id"], "title": rec["title"]}


@app.put("/api/recordings/{rid}/chunks/{seq}")
async def put_chunk(rid: str, seq: int, request: Request):
    rec = _get(rid)
    if rec["status"] != "recording":
        raise HTTPException(409, "This recording is no longer accepting audio")
    if seq < 0 or seq > 999999:
        raise HTTPException(400, "Bad chunk number")
    body = await request.body()
    if len(body) > MAX_CHUNK_BYTES:
        raise HTTPException(413, "Chunk too large")
    chunks = worker.rec_dir(rid) / "chunks"
    chunks.mkdir(parents=True, exist_ok=True)
    tmp = chunks / f"{seq:06d}.tmp"
    tmp.write_bytes(body)
    tmp.rename(chunks / f"{seq:06d}.part")  # retries of the same chunk just overwrite it
    files = list(chunks.glob("*.part"))
    db.update(rid, chunk_count=len(files), bytes=sum(f.stat().st_size for f in files), last_chunk_at=time.time())
    return {"ok": True}


class Complete(BaseModel):
    duration: float | None = None


@app.post("/api/recordings/{rid}/complete")
def complete(rid: str, body: Complete):
    rec = _get(rid)
    if rec["status"] != "recording":
        return _summary(rec)
    if rec["chunk_count"] == 0:
        shutil.rmtree(worker.rec_dir(rid), ignore_errors=True)
        db.delete(rid)
        raise HTTPException(400, "No audio was recorded")
    db.update(rid, status="queued", duration=body.duration, progress=0.0, stage="Waiting in queue")
    worker.wake()
    return _summary(db.get(rid))


@app.post("/api/upload")
async def upload(file: UploadFile = File(...), title: str = Form(""), kind: str = Form("meeting"),
                 num_speakers: str = Form("")):
    kind = kind if kind in ("meeting", "dictation") else "meeting"
    rid = uuid.uuid4().hex
    d = worker.rec_dir(rid)
    d.mkdir(parents=True, exist_ok=True)
    name = Path(file.filename or "audio").name
    ext = (Path(name).suffix or ".bin")[:10]
    dest = d / f"upload{ext}"
    size = 0
    with open(dest, "wb") as out:
        while chunk := await file.read(1 << 20):
            out.write(chunk)
            size += len(chunk)
    if size == 0:
        shutil.rmtree(d, ignore_errors=True)
        raise HTTPException(400, "The file is empty")
    db.create(
        id=rid,
        title=(title.strip() or Path(name).stem)[:200],
        kind=kind,
        source="upload",
        status="queued",
        stage="Waiting in queue",
        bytes=size,
        upload_name=name,
        num_speakers=_speakers_arg(num_speakers),
    )
    worker.wake()
    return _summary(db.get(rid))


@app.get("/api/recordings/{rid}")
def get_recording(rid: str):
    rec = _get(rid)
    out = _full(rec)
    out["queue_position"] = _queue_position(rid)
    return out


class Patch(BaseModel):
    title: str | None = None
    speaker_names: dict[str, str] | None = None


@app.patch("/api/recordings/{rid}")
def patch_recording(rid: str, body: Patch):
    rec = _get(rid)
    fields = {}
    if body.title is not None and body.title.strip():
        fields["title"] = body.title.strip()[:200]
    if body.speaker_names is not None:
        speakers = rec["speakers"]
        for sid, name in body.speaker_names.items():
            if sid in speakers:
                speakers[sid]["name"] = name.strip()[:60]
        fields["speakers"] = speakers
    if fields:
        db.update(rid, **fields)
    return _full(db.get(rid))


class SegmentEdit(BaseModel):
    text: str


@app.put("/api/recordings/{rid}/segments/{index}")
def edit_segment(rid: str, index: int, body: SegmentEdit):
    rec = _get(rid)
    segs = rec["segments"]
    if not 0 <= index < len(segs):
        raise HTTPException(404, "No such line")
    segs[index]["text"] = body.text.strip()
    db.update(rid, segments=segs, search_text=" ".join(s["text"] for s in segs))
    return {"ok": True}


class Retry(BaseModel):
    num_speakers: int | None = None


@app.post("/api/recordings/{rid}/retry")
def retry(rid: str, body: Retry | None = None):
    rec = _get(rid)
    if rec["status"] in ("recording", "processing"):
        raise HTTPException(409, "It's still running")
    if rec["audio_deleted"]:
        raise HTTPException(409, "The audio for this note has been deleted")
    fields = {}
    if body is not None and body.num_speakers is not None:
        fields["num_speakers"] = _speakers_arg(body.num_speakers)
    db.update(rid, status="queued", progress=0.0, stage="Waiting in queue", error=None, **fields)
    worker.wake()
    return _summary(db.get(rid))


@app.delete("/api/recordings/{rid}")
def delete_recording(rid: str):
    rec = _get(rid)
    for p in _parts(rec):
        shutil.rmtree(worker.rec_dir(p["id"]), ignore_errors=True)
        db.delete(p["id"])
    return {"ok": True}


@app.get("/api/recordings/{rid}/audio")
def audio(rid: str, request: Request):
    _get(rid)
    path = worker.audio_path(rid)
    if not path.exists():
        raise HTTPException(404, "No audio")
    size = path.stat().st_size
    rng = request.headers.get("range")
    headers = {"Accept-Ranges": "bytes", "Cache-Control": "private, max-age=3600"}
    if not rng:
        return FileResponse(path, media_type="audio/webm", headers=headers)
    m = re.match(r"bytes=(\d*)-(\d*)", rng)
    if not m:
        raise HTTPException(416, "Bad range")
    start = int(m.group(1)) if m.group(1) else max(0, size - int(m.group(2) or 0))
    end = int(m.group(2)) if m.group(1) and m.group(2) else size - 1
    end = min(end, size - 1)
    if start > end:
        return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})

    def body():
        with open(path, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                data = f.read(min(1 << 16, left))
                if not data:
                    break
                left -= len(data)
                yield data

    headers.update({"Content-Range": f"bytes {start}-{end}/{size}", "Content-Length": str(end - start + 1)})
    return StreamingResponse(body(), status_code=206, media_type="audio/webm", headers=headers)


def _ts(sec: float) -> str:
    sec = int(sec or 0)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _export(rec: dict, fmt: str) -> str:
    when = datetime.fromtimestamp(rec["created_at"]).strftime("%a %b %d, %Y %I:%M %p")
    lines = []
    if fmt == "md":
        lines += [f"# {rec['title']}", ""]
        meta = [when]
        if rec["duration"]:
            meta.append(_ts(rec["duration"]))
        if rec["kind"] == "meeting" and rec["speakers"]:
            names = ", ".join(_speaker_name(rec, s) for s in rec["speakers"])
            meta.append(f"Speakers: {names}")
        lines += ["*" + " · ".join(meta) + "*", ""]
    else:
        lines += [rec["title"], when, ""]
    for i, part in enumerate(_parts(rec)):
        if i > 0:
            added = datetime.fromtimestamp(part["created_at"]).strftime("%b %d, %I:%M %p")
            lines += ["", f"## Added {added}" if fmt == "md" else f"--- Added {added} ---", ""]
        for seg in part["segments"]:
            if rec["kind"] == "meeting":
                name = _speaker_name(rec, seg["speaker"])
                if fmt == "md":
                    lines.append(f"**{name}** [{_ts(seg['start'])}]: {seg['text']}")
                else:
                    lines.append(f"[{_ts(seg['start'])}] {name}: {seg['text']}")
                lines.append("")
            else:
                lines.append(seg["text"])
                lines.append("")
    return "\n".join(lines).rstrip() + "\n"


@app.get("/api/recordings/{rid}/export.{fmt}")
def export(rid: str, fmt: str):
    if fmt not in ("md", "txt"):
        raise HTTPException(404, "Unknown format")
    rec = _get(rid)
    safe = re.sub(r"[^A-Za-z0-9 ._-]+", "", rec["title"]).strip() or "transcript"
    return PlainTextResponse(
        _export(rec, fmt),
        media_type="text/markdown; charset=utf-8" if fmt == "md" else "text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{safe}.{fmt}"'},
    )


@app.get("/api/recordings/{rid}/text")
def text(rid: str):
    return PlainTextResponse(_export(_get(rid), "txt"))


# ---------- web app ----------

app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.exception_handler(404)
async def not_found(request: Request, exc):
    if request.url.path.startswith("/api/"):
        detail = getattr(exc, "detail", "Not found")
        return JSONResponse({"detail": detail}, status_code=404)
    return FileResponse(STATIC / "index.html")
