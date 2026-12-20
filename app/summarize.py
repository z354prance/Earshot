"""AI meeting summaries with a small local LLM (CPU only, via llama.cpp).

The summary is a short recap, the decisions made and the action items, written
from the finished transcript. It runs in the same worker as transcription, one
job at a time, and never while the speech models are loaded, so RAM peaks stay
where they were. The model (Qwen3.5 4B, 4-bit, about 2.7 GB) is downloaded the
first time a summary is made, and unloaded again when the queue is idle.

Transcripts that don't fit the model's context are summarized in parts, then
the parts' notes are combined into one summary.
"""
import gc
import json
import logging
import platform
import re
import threading
import time
from typing import Callable

from . import config, db, models

log = logging.getLogger("earshot.summarize")

Progress = Callable[[str], None]

_llm = None
_lock = threading.Lock()

MAX_OUTPUT_TOKENS = 1200
PROMPT_OVERHEAD = 600          # system prompt + chat template, in tokens
MIN_WORDS_AUTO = 40            # shorter transcripts aren't summarized automatically

SCHEMA = {
    "type": "object",
    "properties": {
        "recap": {"type": "string"},
        "decisions": {"type": "array", "items": {"type": "string"}, "maxItems": 15},
        "action_items": {
            "type": "array",
            "maxItems": 20,
            "items": {
                "type": "object",
                "properties": {
                    "task": {"type": "string"},
                    "owner": {"type": "string"},
                    "due": {"type": "string"},
                },
                "required": ["task", "owner", "due"],
            },
        },
    },
    "required": ["recap", "decisions", "action_items"],
}

RULES = """Rules:
- Use only what is in the transcript. Never invent names, dates, numbers or commitments.
- Refer to people by the names shown in the transcript ("Me" is the person who recorded it).
- recap: 2 to 4 plain sentences on what the conversation was about and where it ended up.
- decisions: things that were agreed or settled. Leave the list empty if nothing was decided.
- action_items: concrete follow-ups someone said they or another person would do.
  task starts with a verb. owner is the person responsible, or "" if unclear.
  due is the deadline as said in the conversation (e.g. "Friday"), or "" if none.
- Be brief. Skip small talk. The transcript comes from speech recognition, so
  read past obvious mis-heard words.
Reply with JSON only."""

SYSTEM = "You write short, accurate notes from meeting transcripts.\n\n" + RULES

SYSTEM_DICTATION = (
    "You write short, accurate notes from voice memos. The transcript is one person "
    "dictating. In recap, summarize what they said; list any decisions and to-dos.\n\n" + RULES
)

SYSTEM_COMBINE = (
    "You combine notes from consecutive parts of one long meeting into a single set of notes. "
    "Write one recap for the whole meeting, and merge duplicate decisions and action items.\n\n" + RULES
)


# ---------- settings ----------

def enabled() -> bool:
    """Whether meetings are summarized automatically (the Settings toggle)."""
    v = db.get_setting("summaries")
    return config.SUMMARIES_DEFAULT if v is None else v == "1"


def set_enabled(on: bool) -> None:
    db.set_setting("summaries", "1" if on else "0")


def unsupported_reason() -> str | None:
    """llama.cpp is built for x86-64 CPUs with AVX2 (2013 or newer). Older CPUs
    would crash the whole app with an illegal instruction, so check first."""
    if platform.machine().lower() not in ("x86_64", "amd64"):
        return None
    try:
        with open("/proc/cpuinfo") as f:
            flags = next((ln for ln in f if ln.startswith("flags")), "").split()
    except OSError:
        return None
    missing = [x for x in ("avx2", "fma", "f16c") if x not in flags]
    if missing:
        return "This server's CPU doesn't support AVX2, which the summary model needs."
    return None


def model_downloaded() -> bool:
    p = config.SUMMARY_MODEL_PATH
    return p.is_file() and p.stat().st_size > 0


# ---------- transcript text ----------

def speaker_name(rec: dict, sid: str) -> str:
    info = (rec.get("speakers") or {}).get(sid) or {}
    if info.get("name"):
        return info["name"]
    try:
        if sid == "me":
            return "Me"
        return f"Speaker {int(sid.split('_')[1]) + 1}"
    except (IndexError, ValueError):
        return "Speaker"


def transcript_lines(rec: dict, parts: list[dict]) -> list[str]:
    lines = []
    for part in parts:
        for seg in part.get("segments") or []:
            text = (seg.get("text") or "").strip()
            if not text:
                continue
            if rec["kind"] == "meeting":
                lines.append(f"{speaker_name(rec, seg.get('speaker', ''))}: {text}")
            else:
                lines.append(text)
    return lines


def word_count(lines: list[str]) -> int:
    return sum(len(ln.split()) for ln in lines)


# ---------- model ----------

def _ensure_model(progress: Progress) -> str:
    path = config.SUMMARY_MODEL_PATH
    if model_downloaded():
        return str(path)
    progress("Downloading the summary model (one time, about 2.7 GB)")
    last = {"t": 0.0}

    def on_progress(frac: float) -> None:
        if time.time() - last["t"] > 1:
            last["t"] = time.time()
            progress(f"Downloading the summary model (one time) · {round(frac * 100)}%")

    tmp = models.download_file(config.SUMMARY_MODEL_URL, path, on_progress)
    tmp.rename(path)
    return str(path)


def _load(progress: Progress):
    global _llm
    with _lock:
        if _llm is None:
            path = _ensure_model(progress)
            progress("Loading the summary model")
            from llama_cpp import Llama  # imported late: loads the native library

            _llm = Llama(
                model_path=path,
                n_ctx=config.SUMMARY_CONTEXT,
                n_threads=config.THREADS,
                n_threads_batch=config.THREADS,
                n_batch=512,
                # Read the weights into RAM instead of mapping the file: with
                # llama.cpp's CPU weight repacking, mmap costs ~1.3 GB more RSS.
                use_mmap=False,
                verbose=False,
            )
            log.info("Summary model loaded (%s, context %d)", path, config.SUMMARY_CONTEXT)
        return _llm


def unload() -> None:
    global _llm
    with _lock:
        loaded = _llm is not None
        if loaded:
            try:
                _llm.close()
            except Exception:  # noqa: BLE001
                pass
        _llm = None
    if loaded:
        import ctypes
        gc.collect()
        try:
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except Exception:  # noqa: BLE001
            pass
        log.info("Summary model unloaded while idle")


def _tokens(llm, text: str) -> int:
    return len(llm.tokenize(text.encode("utf-8"), add_bos=False, special=False))


def _ask(llm, system: str, user: str, progress: Progress, stage: str) -> dict:
    progress(stage)
    stream = llm.create_chat_completion(
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        response_format={"type": "json_object", "schema": SCHEMA},
        temperature=0.3,
        top_p=0.8,
        top_k=20,
        min_p=0.0,
        repeat_penalty=1.05,
        max_tokens=MAX_OUTPUT_TOKENS,
        stream=True,
    )
    out = []
    for i, chunk in enumerate(stream):
        delta = chunk["choices"][0].get("delta", {}).get("content")
        if delta:
            out.append(delta)
        if i == 0:
            progress("Writing the summary")
    text = "".join(out).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # A cut-off answer (hit max tokens): keep whatever parsed cleanly.
        m = re.search(r'"recap"\s*:\s*"((?:[^"\\]|\\.)*)"', text)
        if m:
            return {"recap": json.loads(f'"{m.group(1)}"'), "decisions": [], "action_items": []}
        raise RuntimeError("The summary model returned something that wasn't valid JSON") from None


def _clean(raw: dict) -> dict:
    def s(v) -> str:
        return re.sub(r"\s+", " ", str(v or "")).strip()

    recap = s(raw.get("recap"))
    decisions, seen = [], set()
    for d in raw.get("decisions") or []:
        d = s(d)
        if d and d.lower() not in seen:
            seen.add(d.lower())
            decisions.append(d)
    items, seen = [], set()
    for a in raw.get("action_items") or []:
        if isinstance(a, str):
            a = {"task": a}
        task = s(a.get("task"))
        if not task or task.lower() in seen:
            continue
        seen.add(task.lower())
        owner, due = s(a.get("owner")), s(a.get("due"))
        if owner.lower() in ("unknown", "unclear", "none", "n/a", "tbd"):
            owner = ""
        if due.lower() in ("unknown", "none", "n/a", "tbd", "not specified"):
            due = ""
        items.append({"task": task, "owner": owner, "due": due})
    return {"recap": recap, "decisions": decisions, "action_items": items}


def _split_long(llm, line: str, budget: int) -> list[str]:
    """Cut one line that alone is over budget (a long dictation) into word runs."""
    words, out, cur = line.split(), [], []
    for w in words:
        cur.append(w)
        if len(cur) % 50 == 0 and _tokens(llm, " ".join(cur)) > budget * 0.9:
            out.append(" ".join(cur))
            cur = []
    if cur:
        out.append(" ".join(cur))
    return out


def _chunks(llm, lines: list[str], budget: int) -> list[str]:
    """Split transcript lines into pieces that each fit in `budget` tokens."""
    pieces, cur, used = [], [], 0
    for ln in lines:
        n = _tokens(llm, ln) + 1
        subs = _split_long(llm, ln, budget) if n > budget else [ln]
        for sub in subs:
            n = _tokens(llm, sub) + 1 if len(subs) > 1 else n
            if used + n > budget and cur:
                pieces.append("\n".join(cur))
                cur, used = [], 0
            cur.append(sub)
            used += n
    if cur:
        pieces.append("\n".join(cur))
    return pieces


def summarize(rec: dict, parts: list[dict], progress: Progress) -> dict:
    lines = transcript_lines(rec, parts)
    if not lines:
        raise RuntimeError("There's no transcript to summarize")
    started = time.time()
    llm = _load(progress)
    meeting = rec["kind"] == "meeting"
    system = SYSTEM if meeting else SYSTEM_DICTATION
    head = f"Title: {rec['title']}\n" if rec.get("title") else ""
    budget = config.SUMMARY_CONTEXT - MAX_OUTPUT_TOKENS - PROMPT_OVERHEAD - _tokens(llm, head)
    pieces = _chunks(llm, lines, budget)

    if len(pieces) == 1:
        label = "meeting transcript" if meeting else "voice memo transcript"
        raw = _ask(llm, system, f"{head}{label.capitalize()}:\n\n{pieces[0]}",
                   progress, "Reading the transcript")
    else:
        notes = []
        for i, piece in enumerate(pieces, 1):
            part = _ask(llm, system,
                        f"{head}This is part {i} of {len(pieces)} of a long meeting.\n\nTranscript, part {i}:\n\n{piece}",
                        progress, f"Reading the transcript (part {i} of {len(pieces)})")
            notes.append(_clean(part))
        joined = "\n\n".join(f"Notes from part {i}:\n{json.dumps(n, ensure_ascii=False)}"
                             for i, n in enumerate(notes, 1))
        raw = _ask(llm, SYSTEM_COMBINE, f"{head}{joined}", progress, "Combining the parts")

    out = _clean(raw)
    out.update(
        generated_at=time.time(),
        model=config.SUMMARY_MODEL_PATH.stem,
        seconds=round(time.time() - started, 1),
        passes=len(pieces) + (1 if len(pieces) > 1 else 0),
    )
    return out
