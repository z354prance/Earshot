"""Earshot web server: API + static web app."""
import logging
import os
import re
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

from . import auth, config, db, models, notes, summarize, worker

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("earshot")

STATIC = Path(__file__).parent / "static"
MAX_CHUNK_BYTES = 20 * 1024 * 1024
ID_RE = re.compile(r"^[a-f0-9]{32}$")

@asynccontextmanager
async def lifespan(_app):
    config.AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    db.init()
    notes.init()
    auth.init()
    models.start_background_download()
    worker.start()
    log.info("Earshot started: data=%s threads=%s", config.DATA_DIR, config.THREADS)
    yield


app = FastAPI(title="Earshot", docs_url=None, redoc_url=None, lifespan=lifespan)
app.include_router(notes.router)

PUBLIC_PREFIXES = ("/static/", "/api/auth/")
PUBLIC_PATHS = {"/", "/healthz", "/favicon.ico"}
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


def client_ip(request: Request) -> str:
    # uvicorn has already applied X-Forwarded-For, but only from trusted proxies.
    return request.client.host if request.client else "unknown"


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    # CSRF: on top of SameSite cookies, every change must carry a custom header.
    # Other sites can't add one (browsers would need a CORS grant we never give),
    # and unlike Origin/Host checks it works behind any reverse proxy.
    if request.method in UNSAFE and request.headers.get("x-earshot") != "1":
        return JSONResponse({"detail": "Missing request header"}, status_code=403)
    if auth.DISABLED or path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES) or not path.startswith("/api/"):
        response = await call_next(request)
    else:
        u = auth.session_user(request.cookies.get(auth.COOKIE))
        if u is None:
            return JSONResponse({"detail": "Not signed in"}, status_code=401)
        request.state.user = u
        response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    return response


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
        "summary_status": rec.get("summary_status"),
        "recap": (rec.get("summary") or {}).get("recap") or None,
    }


_speaker_name = summarize.speaker_name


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
            "audio_deleted": bool(p["audio_deleted"]),
            "audio_expires_at": worker.audio_expires_at(p),
            "segments": p["segments"],
        })
    out = _summary(rec)
    out.update(
        speakers=rec["speakers"],
        consent_at=rec["consent_at"],
        num_speakers=rec["num_speakers"],
        parts=parts,
        upload_name=rec["upload_name"],
        summary=rec.get("summary"),
        summary_stage=rec.get("summary_stage"),
        summary_error=rec.get("summary_error"),
        summary_position=_summary_position(rec["id"]),
    )
    return out


def _summary_position(rid: str) -> int | None:
    """Place in the summary queue, counting transcriptions that run first."""
    rows = db.query("SELECT id FROM recordings WHERE summary_status = 'queued' ORDER BY summary_queued_at")
    for i, r in enumerate(rows):
        if r["id"] == rid:
            ahead = db.scalar("SELECT COUNT(*) FROM recordings WHERE status IN ('queued', 'processing')") or 0
            running = db.scalar("SELECT COUNT(*) FROM recordings WHERE summary_status = 'running'") or 0
            return i + 1 + ahead + running
    return None


def _queue_position(rid: str) -> int | None:
    rows = db.query("SELECT id FROM recordings WHERE status = 'queued' ORDER BY created_at")
    for i, r in enumerate(rows):
        if r["id"] == rid:
            return i + 1
    return None


# ---------- login ----------

def _set_cookie(request: Request, response: Response, token: str, life: int, remember: bool) -> None:
    response.set_cookie(
        auth.COOKIE, token,
        max_age=life if remember else None,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="lax",
        path="/",
    )


@app.get("/api/auth/state")
def auth_state(request: Request):
    u = None if auth.DISABLED else auth.session_user(request.cookies.get(auth.COOKIE))
    return {
        "disabled": auth.DISABLED,
        "setup_needed": auth.setup_needed(),
        "signed_in": auth.DISABLED or u is not None,
        "username": u["username"] if u else None,
    }


class SetupBody(BaseModel):
    code: str
    username: str
    password: str


@app.post("/api/auth/setup")
def auth_setup(body: SetupBody, request: Request, response: Response):
    ip = client_ip(request)
    wait = auth.locked_out(ip)
    if wait:
        raise HTTPException(429, f"Too many attempts. Try again in {wait // 60 + 1} minutes.")
    name = body.username.strip()
    if not name or len(name) > 60:
        raise HTTPException(400, "Choose a username.")
    problem = auth.password_problem(body.password)
    if problem:
        raise HTTPException(400, problem)
    try:
        u = auth.create_user(body.code, name, body.password)
    except PermissionError as exc:
        auth.record_failure(ip)
        raise HTTPException(403, str(exc)) from None
    token, life = auth.create_session(u["id"], True, ip, request.headers.get("user-agent", ""))
    _set_cookie(request, response, token, life, True)
    return {"ok": True, "username": u["username"]}


class LoginBody(BaseModel):
    username: str
    password: str
    remember: bool = True


@app.post("/api/auth/login")
def auth_login(body: LoginBody, request: Request, response: Response):
    if auth.DISABLED:
        return {"ok": True}
    ip = client_ip(request)
    wait = auth.locked_out(ip)
    if wait:
        raise HTTPException(429, f"Too many failed attempts. Try again in {wait // 60 + 1} minutes.")
    u = auth.check_login(body.username, body.password)
    if u is None:
        auth.record_failure(ip)
        time.sleep(0.5)
        raise HTTPException(401, "Wrong username or password.")
    auth.clear_failures(ip)
    token, life = auth.create_session(u["id"], body.remember, ip, request.headers.get("user-agent", ""))
    _set_cookie(request, response, token, life, body.remember)
    log.info("Signed in from %s", ip)
    return {"ok": True, "username": u["username"]}


@app.post("/api/auth/logout")
def auth_logout(request: Request, response: Response):
    auth.end_session(request.cookies.get(auth.COOKIE))
    response.delete_cookie(auth.COOKIE, path="/")
    return {"ok": True}


def _require_session(request: Request) -> dict:
    u = auth.session_user(request.cookies.get(auth.COOKIE))
    if u is None:
        raise HTTPException(401, "Not signed in")
    return u


@app.post("/api/auth/logout-others")
def auth_logout_others(request: Request):
    _require_session(request)
    n = auth.end_other_sessions(request.cookies.get(auth.COOKIE))
    return {"ok": True, "ended": n}


class PasswordBody(BaseModel):
    current: str
    new: str


@app.post("/api/auth/password")
def auth_password(body: PasswordBody, request: Request):
    u = _require_session(request)
    ip = client_ip(request)
    if auth.locked_out(ip):
        raise HTTPException(429, "Too many failed attempts. Try again later.")
    if not auth.verify_password(body.current, u["pw_hash"]):
        auth.record_failure(ip)
        raise HTTPException(403, "Your current password isn't right.")
    problem = auth.password_problem(body.new)
    if problem:
        raise HTTPException(400, problem)
    auth.set_password(body.new)
    auth.end_other_sessions(request.cookies.get(auth.COOKIE))
    return {"ok": True}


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
        "keep_audio_hours": config.KEEP_AUDIO_HOURS,
        "diarization_threshold": config.DIARIZATION_THRESHOLD,
        "auth": not auth.DISABLED,
        "username": (auth.user() or {}).get("username") if not auth.DISABLED else None,
        "sessions": auth.session_count() if not auth.DISABLED else 0,
        "queued": db.scalar("SELECT COUNT(*) FROM recordings WHERE status = 'queued'"),
        "processing": db.scalar("SELECT COUNT(*) FROM recordings WHERE status = 'processing'"),
        "storage_bytes": size(config.AUDIO_DIR) + (config.DB_PATH.stat().st_size if config.DB_PATH.exists() else 0),
        "model_bytes": size(config.MODELS_DIR),
        "summaries": {
            "enabled": summarize.enabled(),
            "unsupported": summarize.unsupported_reason(),
            "model": config.SUMMARY_MODEL_PATH.stem,
            "downloaded": summarize.model_downloaded(),
            "context": config.SUMMARY_CONTEXT,
        },
    }


class SettingsBody(BaseModel):
    summaries: bool | None = None


@app.patch("/api/settings")
def update_settings(body: SettingsBody):
    if body.summaries is not None:
        summarize.set_enabled(body.summaries)
    return {"summaries": summarize.enabled()}


@app.get("/api/recordings")
def list_recordings(kind: str = "", q: str = "", limit: int = 200):
    sql = "SELECT * FROM recordings WHERE parent_id IS NULL"
    args: list = []
    if kind in ("meeting", "dictation"):
        sql += " AND kind = ?"
        args.append(kind)
    if q.strip():
        like = f"%{q.strip()}%"
        sql += (" AND (title LIKE ? OR search_text LIKE ? OR summary LIKE ? OR id IN "
                "(SELECT parent_id FROM recordings WHERE parent_id IS NOT NULL AND search_text LIKE ?))")
        args += [like, like, like, like]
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


@app.post("/api/recordings/{rid}/summary")
def request_summary(rid: str):
    """Make (or remake) the AI summary. Works whether or not automatic summaries are on."""
    rec = _get(rid)
    if rec["parent_id"]:
        rec = _get(rec["parent_id"])
    reason = summarize.unsupported_reason()
    if reason:
        raise HTTPException(409, reason)
    parts = _parts(rec)
    if any(p["status"] in ("recording", "queued", "processing") for p in parts):
        raise HTTPException(409, "Wait for the transcription to finish first")
    if not summarize.transcript_lines(rec, parts):
        raise HTTPException(409, "There's no transcript to summarize")
    worker.queue_summary(rec["id"])
    return _full(db.get(rec["id"]))


@app.delete("/api/recordings/{rid}/summary")
def delete_summary(rid: str):
    rec = _get(rid)
    if rec["summary_status"] == "running":
        raise HTTPException(409, "The summary is being written right now")
    db.update(rid, summary=None, summary_status=None, summary_stage=None, summary_error=None)
    return _full(db.get(rid))


@app.delete("/api/recordings/{rid}")
def delete_recording(rid: str):
    rec = _get(rid)
    for p in _parts(rec):
        shutil.rmtree(worker.rec_dir(p["id"]), ignore_errors=True)
        db.delete(p["id"])
        notes.forget_recording(p["id"])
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
    lines += _export_summary(rec.get("summary"), fmt)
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


def _export_summary(summary: dict | None, fmt: str) -> list[str]:
    if not summary:
        return []
    md = fmt == "md"
    out = ["## Summary" if md else "SUMMARY", ""]
    if summary.get("recap"):
        out += [summary["recap"], ""]
    if summary.get("decisions"):
        out += ["### Decisions" if md else "Decisions:", ""]
        out += [f"- {d}" for d in summary["decisions"]] + [""]
    if summary.get("action_items"):
        out += ["### Action items" if md else "Action items:", ""]
        for a in summary["action_items"]:
            extra = " · ".join(x for x in (a.get("owner"), f"due {a['due']}" if a.get("due") else "") if x)
            box = "- [ ] " if md else "- "
            out.append(f"{box}{a['task']}" + (f" ({extra})" if extra else ""))
        out.append("")
    out += ["## Transcript" if md else "TRANSCRIPT", ""]
    return out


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
