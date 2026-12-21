"""Written notes: folders, tags, pinning, and links to recordings.

A note is free text (a light Markdown: headings, bullets, "- [ ]" checklists, quotes).
A timestamp chip is written as  [12:04](ts:<recording id>:<seconds>)  and the web app
turns it into a button that jumps into that recording's transcript.
"""
import json
import re
import time
import uuid

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from . import db, summarize, worker

router = APIRouter(prefix="/api")

ID_RE = re.compile(r"^[a-f0-9]{32}$")
TAG_RE = re.compile(r"[^\w\-]+", re.UNICODE)

SCHEMA = """
CREATE TABLE IF NOT EXISTS folders (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    parent_id  TEXT,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS notes (
    id         TEXT PRIMARY KEY,
    title      TEXT NOT NULL DEFAULT '',
    body       TEXT NOT NULL DEFAULT '',
    folder_id  TEXT,
    pinned     INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_notes_folder ON notes(folder_id);
CREATE TABLE IF NOT EXISTS note_tags (
    note_id TEXT NOT NULL,
    tag     TEXT NOT NULL,
    PRIMARY KEY (note_id, tag)
);
CREATE INDEX IF NOT EXISTS idx_note_tags_tag ON note_tags(tag);
CREATE TABLE IF NOT EXISTS note_recordings (
    note_id      TEXT NOT NULL,
    recording_id TEXT NOT NULL,
    created_at   REAL NOT NULL,
    PRIMARY KEY (note_id, recording_id)
);
CREATE INDEX IF NOT EXISTS idx_note_rec_rec ON note_recordings(recording_id);
"""


def init() -> None:
    with db.cursor() as c:
        c.executescript(SCHEMA)


def forget_recording(rid: str) -> None:
    """Called when a recording is deleted."""
    with db.cursor() as c:
        c.execute("DELETE FROM note_recordings WHERE recording_id = ?", (rid,))


def _q(sql: str, args=()) -> list[dict]:
    with db.cursor() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def _x(sql: str, args=()) -> None:
    with db.cursor() as c:
        c.execute(sql, args)


def _clean_tag(t: str) -> str:
    return TAG_RE.sub("-", t.strip().lstrip("#").lower()).strip("-")[:40]


def _folder_or_404(fid: str) -> dict:
    rows = _q("SELECT * FROM folders WHERE id = ?", (fid,)) if ID_RE.match(fid or "") else []
    if not rows:
        raise HTTPException(404, "No such folder")
    return rows[0]


def _note_or_404(nid: str) -> dict:
    rows = _q("SELECT * FROM notes WHERE id = ?", (nid,)) if ID_RE.match(nid or "") else []
    if not rows:
        raise HTTPException(404, "No such note")
    return rows[0]


def _folder_paths(folders: list[dict]) -> dict[str, str]:
    by_id = {f["id"]: f for f in folders}
    out = {}
    for f in folders:
        names, seen, cur = [], set(), f
        while cur and cur["id"] not in seen:
            seen.add(cur["id"])
            names.append(cur["name"])
            cur = by_id.get(cur["parent_id"])
        out[f["id"]] = " / ".join(reversed(names))
    return out


def _descendants(folders: list[dict], fid: str) -> set[str]:
    out, todo = {fid}, [fid]
    while todo:
        cur = todo.pop()
        for f in folders:
            if f["parent_id"] == cur and f["id"] not in out:
                out.add(f["id"])
                todo.append(f["id"])
    return out


def _plain(body: str) -> str:
    s = re.sub(r"\[([^\]]*)\]\(ts:[a-f0-9]{32}:[\d.]+\)", r"\1", body)
    s = re.sub(r"^\s*(#+\s*|>\s*|[-*]\s*(\[[ xX]\]\s*)?)", "", s, flags=re.M)
    return re.sub(r"\s+", " ", s).strip()


def _note_row(n: dict, tags: dict, links: dict, paths: dict, kinds: dict, recaps: dict) -> dict:
    nid = n["id"]
    plain = _plain(n["body"])
    if not plain:
        plain = recaps.get(nid, "")
    return {
        "id": nid,
        "title": n["title"],
        "snippet": plain[:180],
        "folder_id": n["folder_id"],
        "folder_path": paths.get(n["folder_id"], ""),
        "pinned": bool(n["pinned"]),
        "tags": sorted(tags.get(nid, [])),
        "recording_count": len(links.get(nid, [])),
        "kinds": sorted(kinds.get(nid, set())),
        "created_at": n["created_at"],
        "updated_at": n["updated_at"],
        "words": len(n["body"].split()),
    }


def _bulk(notes: list[dict]):
    ids = [n["id"] for n in notes]
    tags: dict[str, list] = {}
    links: dict[str, list] = {}
    kinds: dict[str, set] = {}
    recaps: dict[str, str] = {}
    if ids:
        marks = ",".join("?" * len(ids))
        for r in _q(f"SELECT note_id, tag FROM note_tags WHERE note_id IN ({marks})", ids):
            tags.setdefault(r["note_id"], []).append(r["tag"])
        for r in _q(
            f"SELECT nr.note_id, nr.recording_id, r.kind, r.summary FROM note_recordings nr "
            f"JOIN recordings r ON r.id = nr.recording_id WHERE nr.note_id IN ({marks}) ORDER BY nr.created_at", ids):
            links.setdefault(r["note_id"], []).append(r["recording_id"])
            kinds.setdefault(r["note_id"], set()).add(r["kind"])
            if r["summary"] and r["note_id"] not in recaps:
                try:
                    recaps[r["note_id"]] = (json.loads(r["summary"]).get("recap") or "")
                except ValueError:
                    pass
    return tags, links, kinds, recaps


# ---------- folders ----------

class FolderBody(BaseModel):
    name: str | None = None
    parent_id: str | None = None
    set_parent: bool = False


@router.get("/notes-meta")
def meta():
    folders = _q("SELECT * FROM folders ORDER BY lower(name)")
    paths = _folder_paths(folders)
    notes = _q("SELECT id, folder_id, pinned FROM notes")
    counts = {f["id"]: 0 for f in folders}
    for n in notes:
        if n["folder_id"] in counts:
            counts[n["folder_id"]] += 1
    tag_rows = _q("SELECT tag, COUNT(*) AS n FROM note_tags GROUP BY tag ORDER BY n DESC, tag")
    return {
        "total": len(notes),
        "pinned": sum(1 for n in notes if n["pinned"]),
        "unfiled": sum(1 for n in notes if not n["folder_id"] or n["folder_id"] not in counts),
        "folders": [{**f, "path": paths[f["id"]], "count": counts[f["id"]]} for f in folders],
        "tags": [{"tag": t["tag"], "count": t["n"]} for t in tag_rows],
    }


@router.post("/folders")
def create_folder(body: FolderBody):
    name = (body.name or "").strip()[:80]
    if not name:
        raise HTTPException(400, "Give the folder a name")
    if body.parent_id:
        _folder_or_404(body.parent_id)
    fid = uuid.uuid4().hex
    _x("INSERT INTO folders (id, name, parent_id, created_at) VALUES (?, ?, ?, ?)",
       (fid, name, body.parent_id or None, time.time()))
    return {"id": fid}


@router.patch("/folders/{fid}")
def patch_folder(fid: str, body: FolderBody):
    _folder_or_404(fid)
    if body.name is not None:
        name = body.name.strip()[:80]
        if not name:
            raise HTTPException(400, "Give the folder a name")
        _x("UPDATE folders SET name = ? WHERE id = ?", (name, fid))
    if body.set_parent:
        if body.parent_id:
            _folder_or_404(body.parent_id)
            if body.parent_id in _descendants(_q("SELECT * FROM folders"), fid):
                raise HTTPException(400, "A folder can't go inside itself")
        _x("UPDATE folders SET parent_id = ? WHERE id = ?", (body.parent_id or None, fid))
    return {"ok": True}


@router.delete("/folders/{fid}")
def delete_folder(fid: str):
    f = _folder_or_404(fid)
    # Sub-folders and notes move up one level; nothing is deleted with the folder.
    _x("UPDATE folders SET parent_id = ? WHERE parent_id = ?", (f["parent_id"], fid))
    _x("UPDATE notes SET folder_id = ? WHERE folder_id = ?", (f["parent_id"], fid))
    _x("DELETE FROM folders WHERE id = ?", (fid,))
    return {"ok": True}


# ---------- notes ----------

@router.get("/notes")
def list_notes(folder: str = "", tag: str = "", q: str = "", kind: str = "", pinned: bool = False, limit: int = 500):
    folders = _q("SELECT * FROM folders")
    paths = _folder_paths(folders)
    sql, args = "SELECT * FROM notes n WHERE 1=1", []
    if folder == "none":
        sql += " AND (n.folder_id IS NULL OR n.folder_id NOT IN (SELECT id FROM folders))"
    elif folder:
        if not any(f["id"] == folder for f in folders):
            return []
        ids = sorted(_descendants(folders, folder))
        sql += f" AND n.folder_id IN ({','.join('?' * len(ids))})"
        args += ids
    if pinned:
        sql += " AND n.pinned = 1"
    t = _clean_tag(tag)
    if t:
        sql += " AND n.id IN (SELECT note_id FROM note_tags WHERE tag = ?)"
        args.append(t)
    if q.strip():
        like = f"%{q.strip()}%"
        sql += (" AND (n.title LIKE ? OR n.body LIKE ? OR n.id IN (SELECT note_id FROM note_tags WHERE tag LIKE ?)"
                " OR n.id IN (SELECT nr.note_id FROM note_recordings nr JOIN recordings r ON r.id = nr.recording_id"
                " WHERE r.title LIKE ? OR r.search_text LIKE ? OR r.summary LIKE ?)"
                " OR n.id IN (SELECT nr.note_id FROM note_recordings nr JOIN recordings c ON c.parent_id = nr.recording_id"
                " WHERE c.search_text LIKE ?))")
        args += [like, like, f"%{q.strip().lstrip('#')}%", like, like, like, like]
    sql += " ORDER BY n.pinned DESC, n.updated_at DESC LIMIT ?"
    args.append(max(1, min(limit, 2000)))
    notes = _q(sql, args)
    tags, links, kinds, recaps = _bulk(notes)
    rows = [_note_row(n, tags, links, paths, kinds, recaps) for n in notes]
    if kind == "written":
        rows = [r for r in rows if not r["recording_count"]]
    elif kind in ("meeting", "dictation"):
        rows = [r for r in rows if kind in r["kinds"]]
    return rows


class NewNote(BaseModel):
    title: str = ""
    body: str = ""
    folder_id: str | None = None
    tags: list[str] = []
    recording_id: str | None = None


@router.post("/notes")
def create_note(body: NewNote):
    if body.folder_id:
        _folder_or_404(body.folder_id)
    nid, now = uuid.uuid4().hex, time.time()
    _x("INSERT INTO notes (id, title, body, folder_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
       (nid, body.title.strip()[:200], body.body[:200_000], body.folder_id or None, now, now))
    for t in body.tags:
        if _clean_tag(t):
            _x("INSERT OR IGNORE INTO note_tags (note_id, tag) VALUES (?, ?)", (nid, _clean_tag(t)))
    if body.recording_id:
        _link(nid, body.recording_id)
    return {"id": nid}


def _top_recording(rid: str) -> dict:
    rec = db.get(rid) if ID_RE.match(rid or "") else None
    if rec is None:
        raise HTTPException(404, "No such recording")
    if rec["parent_id"]:
        rec = db.get(rec["parent_id"]) or rec
    return rec


def _link(nid: str, rid: str) -> None:
    rec = _top_recording(rid)
    _x("INSERT OR IGNORE INTO note_recordings (note_id, recording_id, created_at) VALUES (?, ?, ?)",
       (nid, rec["id"], time.time()))


def _recording_full(rec: dict) -> dict:
    parts = [rec, *db.query("SELECT * FROM recordings WHERE parent_id = ? ORDER BY created_at", (rec["id"],))]
    return {
        "id": rec["id"],
        "title": rec["title"],
        "kind": rec["kind"],
        "status": rec["status"],
        "duration": rec["duration"],
        "created_at": rec["created_at"],
        "speaker_count": len(rec["speakers"]) if rec["kind"] == "meeting" else None,
        "summary": rec.get("summary"),
        "summary_status": rec.get("summary_status"),
        "parts": [{
            "id": p["id"],
            "created_at": p["created_at"],
            "status": p["status"],
            "has_audio": not p["audio_deleted"] and worker.audio_path(p["id"]).exists(),
            "segments": [{
                "start": s["start"], "end": s["end"], "text": s["text"],
                "speaker": summarize.speaker_name(rec, s["speaker"]) if rec["kind"] == "meeting" else "",
                "color_key": s["speaker"],
            } for s in p["segments"]],
        } for p in parts],
    }


def _related(nid: str, tags: list[str]) -> list[dict]:
    rows = _q(
        "SELECT n.id, n.title, COUNT(*) AS score FROM notes n JOIN ("
        " SELECT note_id FROM note_tags WHERE tag IN (SELECT tag FROM note_tags WHERE note_id = ?)"
        " UNION ALL SELECT note_id FROM note_recordings WHERE recording_id IN"
        " (SELECT recording_id FROM note_recordings WHERE note_id = ?)) m ON m.note_id = n.id"
        " WHERE n.id != ? GROUP BY n.id ORDER BY score DESC, n.updated_at DESC LIMIT 6",
        (nid, nid, nid))
    return [{"id": r["id"], "title": r["title"]} for r in rows]


def _full(n: dict) -> dict:
    folders = _q("SELECT * FROM folders")
    paths = _folder_paths(folders)
    tags, links, kinds, recaps = _bulk([n])
    out = _note_row(n, tags, links, paths, kinds, recaps)
    out["body"] = n["body"]
    out["recordings"] = []
    for rid in links.get(n["id"], []):
        rec = db.get(rid)
        if rec:
            out["recordings"].append(_recording_full(rec))
    out["related"] = _related(n["id"], out["tags"])
    return out


@router.get("/notes/{nid}")
def get_note(nid: str):
    return _full(_note_or_404(nid))


class NotePatch(BaseModel):
    title: str | None = None
    body: str | None = None
    folder_id: str | None = None
    set_folder: bool = False
    pinned: bool | None = None
    tags: list[str] | None = None


@router.patch("/notes/{nid}")
def patch_note(nid: str, body: NotePatch):
    _note_or_404(nid)
    sets, args = [], []
    if body.title is not None:
        sets.append("title = ?"); args.append(body.title.strip()[:200])
    if body.body is not None:
        sets.append("body = ?"); args.append(body.body[:200_000])
    if body.set_folder:
        if body.folder_id:
            _folder_or_404(body.folder_id)
        sets.append("folder_id = ?"); args.append(body.folder_id or None)
    if body.pinned is not None:
        sets.append("pinned = ?"); args.append(1 if body.pinned else 0)
    if body.tags is not None:
        _x("DELETE FROM note_tags WHERE note_id = ?", (nid,))
        for t in body.tags:
            if _clean_tag(t):
                _x("INSERT OR IGNORE INTO note_tags (note_id, tag) VALUES (?, ?)", (nid, _clean_tag(t)))
    # Moving, pinning or tagging a note shouldn't reorder it by "last edited".
    if body.title is not None or body.body is not None:
        sets.append("updated_at = ?"); args.append(time.time())
    if sets:
        _x(f"UPDATE notes SET {', '.join(sets)} WHERE id = ?", (*args, nid))
    return _full(_note_or_404(nid))


@router.delete("/notes/{nid}")
def delete_note(nid: str):
    _note_or_404(nid)
    for table in ("note_tags", "note_recordings"):
        _x(f"DELETE FROM {table} WHERE note_id = ?", (nid,))
    _x("DELETE FROM notes WHERE id = ?", (nid,))
    return {"ok": True}


class LinkBody(BaseModel):
    recording_id: str


@router.post("/notes/{nid}/recordings")
def link_recording(nid: str, body: LinkBody):
    _note_or_404(nid)
    _link(nid, body.recording_id)
    return _full(_note_or_404(nid))


@router.delete("/notes/{nid}/recordings/{rid}")
def unlink_recording(nid: str, rid: str):
    _note_or_404(nid)
    _x("DELETE FROM note_recordings WHERE note_id = ? AND recording_id = ?", (nid, rid))
    return _full(_note_or_404(nid))


class InsertBody(BaseModel):
    recording_id: str
    mode: str = "summary"   # summary | checklist


def _action_line(a: dict) -> str:
    extra = " · ".join(x for x in (a.get("owner"), f"due {a['due']}" if a.get("due") else "") if x)
    return f"- [ ] {a['task']}" + (f" ({extra})" if extra else "")


@router.post("/notes/{nid}/insert")
def insert_from_summary(nid: str, body: InsertBody):
    """Append an AI summary (or just its action items as a checklist) to the end of a note."""
    n = _note_or_404(nid)
    rec = _top_recording(body.recording_id)
    sm = rec.get("summary")
    if not sm:
        raise HTTPException(409, "That recording has no summary yet")
    lines: list[str] = []
    items = [_action_line(a) for a in sm.get("action_items") or []]
    if body.mode == "checklist":
        if not items:
            raise HTTPException(409, "The summary has no action items")
        lines += ["## Action items", *items]
    else:
        lines.append(f"## Summary: {rec['title']}")
        if sm.get("recap"):
            lines += ["", sm["recap"]]
        if sm.get("decisions"):
            lines += ["", "### Decisions", *[f"- {d}" for d in sm["decisions"]]]
        if items:
            lines += ["", "### Action items", *items]
    block = "\n".join(lines)
    new_body = (n["body"].rstrip() + "\n\n" + block if n["body"].strip() else block) + "\n"
    _x("UPDATE notes SET body = ?, updated_at = ? WHERE id = ?", (new_body, time.time(), nid))
    _link(nid, rec["id"])
    return _full(_note_or_404(nid))
