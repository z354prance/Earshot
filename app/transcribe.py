"""Speech-to-text and speaker labelling with sherpa-onnx (CPU only), tuned for accuracy.

Pipeline:
  1. ffmpeg decodes the audio to 16 kHz float32. Meeting recordings from the
     browser are stereo: left = your microphone, right = the meeting tab.
  2. Silero VAD finds where people are speaking.
  3. For meetings, speaker diarization (pyannote segmentation + WeSpeaker
     embeddings) labels who spoke when. With a stereo recording this only runs
     on the meeting-tab channel; everything on your mic channel is "Me".
  4. Speech is cut wherever the speaker changes, then nearby speech from the
     same speaker is grouped into windows of up to ~25 s. Longer windows give
     Parakeet more context, which noticeably improves accuracy.
  5. Parakeet TDT transcribes each window with beam search.
  6. Consecutive windows from the same speaker are merged into lines.
"""
import difflib
import json
import logging
import subprocess
import threading
from typing import Callable

import numpy as np
import sherpa_onnx

from . import config

log = logging.getLogger("earshot.transcribe")

_recognizer = None
_diarizer: dict = {}
_lock = threading.Lock()

Progress = Callable[[str, float], None]
SR = config.SAMPLE_RATE

VAD_MAX_SPEECH = 20.0      # longest single VAD segment
WINDOW_MAX = 25.0          # longest stretch sent to Parakeet at once
WINDOW_GAP = 1.0           # join speech separated by less than this
EDGE_PAD = 0.1             # seconds of context kept around each window
MERGE_GAP_SECONDS = 1.5    # join transcript lines from the same speaker
MAX_LINE_SECONDS = 60.0
ME = "me"


# ---------- audio ----------

def channel_count(path: str) -> int:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=channels",
         "-of", "json", path],
        capture_output=True, text=True,
    )
    try:
        return int(json.loads(proc.stdout)["streams"][0]["channels"])
    except Exception:  # noqa: BLE001
        return 1


def decode_audio(path: str, channels: int = 1) -> np.ndarray:
    """Decode to 16 kHz float32. Returns shape (n,) for mono or (channels, n)."""
    cmd = [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
        "-i", path, "-vn", "-ac", str(channels), "-ar", str(SR), "-f", "f32le", "-",
    ]
    proc = subprocess.run(cmd, capture_output=True, check=False)
    if proc.returncode != 0 and not proc.stdout:
        raise RuntimeError(f"ffmpeg could not read the audio: {proc.stderr.decode(errors='replace')[-400:]}")
    x = np.frombuffer(proc.stdout, dtype=np.float32).copy()
    if channels == 1:
        return x
    x = x[: len(x) - len(x) % channels]
    return x.reshape(-1, channels).T.copy()


# ---------- models ----------

def recognizer():
    global _recognizer
    with _lock:
        if _recognizer is None:
            f = config.asr_files()
            _recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
                encoder=f["encoder"],
                decoder=f["decoder"],
                joiner=f["joiner"],
                tokens=f["tokens"],
                num_threads=config.THREADS,
                sample_rate=SR,
                feature_dim=80,
                decoding_method=config.DECODING,
                max_active_paths=4,
                model_type="nemo_transducer",
            )
        return _recognizer


def diarizer(num_speakers: int | None):
    key = num_speakers or 0
    with _lock:
        if key not in _diarizer:
            cfg = sherpa_onnx.OfflineSpeakerDiarizationConfig(
                segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
                    pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                        model=config.segmentation_file()
                    ),
                    num_threads=config.THREADS,
                ),
                embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                    model=str(config.MODELS["embedding"]["path"]),
                    num_threads=config.THREADS,
                ),
                clustering=sherpa_onnx.FastClusteringConfig(
                    num_clusters=num_speakers if num_speakers else -1,
                    threshold=config.DIARIZATION_THRESHOLD,
                ),
                min_duration_on=0.3,
                min_duration_off=0.5,
            )
            if not cfg.validate():
                raise RuntimeError("Speaker diarization config is invalid (models missing?)")
            _diarizer.clear()  # keep at most one cached
            _diarizer[key] = sherpa_onnx.OfflineSpeakerDiarization(cfg)
        return _diarizer[key]


def unload() -> None:
    """Free the models' RAM (several GB for fp16) while the queue is idle."""
    global _recognizer
    with _lock:
        loaded = _recognizer is not None or bool(_diarizer)
        _recognizer = None
        _diarizer.clear()
    if loaded:
        import ctypes
        import gc
        gc.collect()
        try:  # hand freed memory back to the OS (glibc keeps it otherwise)
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except Exception:  # noqa: BLE001
            pass
        log.info("Speech models unloaded while idle")


# ---------- speech finding ----------

def speech_spans(samples: np.ndarray) -> list[tuple[float, float]]:
    """(start, end) seconds of speech according to Silero VAD."""
    vcfg = sherpa_onnx.VadModelConfig()
    vcfg.silero_vad.model = str(config.MODELS["vad"]["path"])
    vcfg.silero_vad.threshold = 0.45
    vcfg.silero_vad.min_silence_duration = 0.4
    vcfg.silero_vad.min_speech_duration = 0.2
    vcfg.silero_vad.max_speech_duration = VAD_MAX_SPEECH
    vcfg.sample_rate = SR
    vcfg.num_threads = 1
    vad = sherpa_onnx.VoiceActivityDetector(vcfg, buffer_size_in_seconds=VAD_MAX_SPEECH * 3)
    window = vcfg.silero_vad.window_size
    out: list[tuple[float, float]] = []

    def drain():
        while not vad.empty():
            seg = vad.front
            out.append((seg.start / SR, (seg.start + len(seg.samples)) / SR))
            vad.pop()

    for i in range(0, len(samples), window):
        vad.accept_waveform(samples[i:i + window])
        drain()
    vad.flush()
    drain()
    return out


def diarize(samples: np.ndarray, num_speakers: int | None, progress: Progress, lo: float, hi: float):
    def cb(done: int, total: int) -> int:
        progress("Finding speakers", lo + (hi - lo) * (done / max(total, 1)))
        return 0

    result = diarizer(num_speakers).process(samples, callback=cb).sort_by_start_time()
    return [(r.start, r.end, int(r.speaker)) for r in result]


def nearest_speaker(start: float, end: float, turns) -> int:
    best, best_overlap = None, 0.0
    for s, e, spk in turns:
        overlap = min(e, end) - max(s, start)
        if overlap > best_overlap:
            best, best_overlap = spk, overlap
    if best is None:
        if not turns:
            return 0
        mid = (start + end) / 2
        best = min(turns, key=lambda t: min(abs(t[0] - mid), abs(t[1] - mid)))[2]
    return best


def label_spans(spans, turns) -> list[tuple[float, float, int]]:
    """Give each speech span a speaker, cutting it where the speaker changes."""
    if not turns:
        return [(s, e, 0) for s, e in spans]
    out = []
    for start, end in spans:
        pieces: list[list] = []
        for s, e, spk in turns:
            a, b = max(s, start), min(e, end)
            if b - a <= 0:
                continue
            if pieces and pieces[-1][2] == spk:
                pieces[-1][1] = max(pieces[-1][1], b)
            else:
                pieces.append([a, b, spk])
        pieces = [p for p in pieces if p[1] - p[0] >= 0.6]  # slivers are boundary noise
        if len(pieces) <= 1:
            out.append((start, end, pieces[0][2] if pieces else nearest_speaker(start, end, turns)))
            continue
        cuts = [start] + [(l[1] + r[0]) / 2 for l, r in zip(pieces, pieces[1:])] + [end]
        for i, p in enumerate(pieces):
            out.append((cuts[i], cuts[i + 1], p[2]))
    return out


def group_windows(units) -> list[tuple[float, float, object]]:
    """Join nearby same-speaker speech into windows of up to WINDOW_MAX seconds."""
    windows: list[list] = []
    for s, e, spk in sorted(units, key=lambda u: u[0]):
        w = windows[-1] if windows else None
        if w and w[2] == spk and s - w[1] <= WINDOW_GAP and e - w[0] <= WINDOW_MAX:
            w[1] = max(w[1], e)
        else:
            windows.append([s, e, spk])
    return [tuple(w) for w in windows]


def recognize(samples: np.ndarray, windows, progress: Progress, lo: float, hi: float, label: str) -> list[dict]:
    rec = recognizer()
    total = len(samples) / SR
    out = []
    for n, (s, e, spk) in enumerate(windows):
        a = int(max(0.0, s - EDGE_PAD) * SR)
        b = int(min(total, e + EDGE_PAD) * SR)
        if b - a >= int(0.2 * SR):
            stream = rec.create_stream()
            stream.accept_waveform(SR, samples[a:b])
            rec.decode_stream(stream)
            text = stream.result.text.strip()
            if text:
                out.append({"start": round(s, 2), "end": round(e, 2), "speaker": spk, "text": text})
        progress(label, lo + (hi - lo) * ((n + 1) / max(len(windows), 1)))
    return out


# ---------- assembling ----------

def _norm(t: str) -> str:
    return "".join(c for c in t.lower() if c.isalnum() or c == " ")


def suppress_echo(mic: np.ndarray, tab: np.ndarray) -> tuple[np.ndarray, bool]:
    """Turn down stretches of the mic channel that only contain meeting audio leaking from speakers.

    Works on 10 ms frames. First finds the delay between the meeting audio and its
    echo on your mic (speaker echo always arrives a little late), then estimates how
    loud the leak normally is, and turns down mic frames that aren't clearly louder
    than that leak. Your own voice is far louder on your mic than the leak is.
    Returns (mic, leak_found).
    """
    hop = int(0.01 * SR)
    n = min(len(mic), len(tab)) // hop
    if n < 200:
        return mic, False
    m = np.sqrt(np.mean(mic[: n * hop].reshape(n, hop) ** 2, axis=1)) + 1e-9
    t = np.sqrt(np.mean(tab[: n * hop].reshape(n, hop) ** 2, axis=1)) + 1e-9
    lm, lt = np.log(m), np.log(t)
    on_level = np.log(0.003)

    best_lag, best_corr = 0, -1.0
    for lag in range(-50, 51):  # +/- 0.5 s; positive = echo arrives after the tab audio
        a, b = (lm[lag:], lt[: n - lag]) if lag >= 0 else (lm[: n + lag], lt[-lag:])
        on = b > on_level
        if on.sum() < 50:
            continue
        c = float(np.corrcoef(a[on], b[on])[0, 1])
        if c > best_corr:
            best_lag, best_corr = lag, c
    if best_corr < 0.3:
        return mic, False  # mic doesn't follow the meeting audio: no meaningful leak

    aligned = np.full(n, 1e-9)
    if best_lag >= 0:
        aligned[best_lag:] = t[: n - best_lag]
    else:
        aligned[: n + best_lag] = t[-best_lag:]
    # Allow for a little timing smear (room reverb, jitter): use the max over +/-30 ms.
    padded = np.pad(aligned, 3, mode="edge")
    aligned = np.max(np.stack([padded[i:i + n] for i in range(7)]), axis=0)

    tab_on = aligned > 0.003
    if tab_on.sum() < 50:
        return mic, False
    leak = float(np.percentile(m[tab_on] / aligned[tab_on], 25))
    if leak < 0.003:
        return mic, False  # browser echo cancellation already removed it
    echo = tab_on & (m < 4.0 * leak * aligned)
    grown = echo.copy()
    for k in (1, 2, 3):
        grown[k:] |= echo[:-k]
        grown[:-k] |= echo[k:]
    # Keep anything clearly louder than the leak, even inside a grown edge.
    grown &= ~(m > 8.0 * leak * aligned)
    out = mic.copy()
    view = out[: n * hop].reshape(n, hop)
    view[grown] *= 0.05  # turn down, not off: hard silence makes the VAD start late
    return out, True


def _words(t: str) -> list[str]:
    return _norm(t).split()


def _trim_echo_edges(text: str, nearby: list[str]) -> str:
    """Strip a leading/trailing run of 3+ words that repeats the meeting audio.

    The edge word may be misheard (e.g. "before" -> "For"), so a run may start one
    word in. A line that is entirely such a run comes back empty.
    """
    words = text.split()
    norm = [_norm(w) for w in words]
    pool = " " + " ".join(" ".join(_words(t)) for t in nearby) + " "

    def found(seq: list[str]) -> bool:
        return len(seq) >= 3 and f" {' '.join(seq)} " in pool

    lead = 0
    for k in range(min(len(words), 14), 2, -1):
        if found(norm[:k]) or (k > 3 and found(norm[1:k])):
            lead = k
            break
    if lead >= len(words):
        return ""
    trail = 0
    rest = len(words) - lead
    for k in range(min(rest, 14), 2, -1):
        if found(norm[len(words) - k:]) or (k > 3 and found(norm[len(words) - k: len(words) - 1])):
            trail = k
            break
    kept = words[lead: len(words) - trail]
    if not kept:
        return ""
    out = " ".join(kept)
    return out[0].upper() + out[1:] if lead else out


def drop_echo(mine: list[dict], theirs: list[dict], trim_edges: bool) -> list[dict]:
    """Remove mic lines (or edges of them) that are the meeting audio leaking through speakers."""
    kept = []
    for m in mine:
        nearby = [t["text"] for t in theirs if t["end"] >= m["start"] - 3 and t["start"] <= m["end"] + 3]
        if any(difflib.SequenceMatcher(None, _norm(m["text"]), _norm(t)).ratio() > 0.6 for t in nearby):
            continue
        text = _trim_echo_edges(m["text"], nearby) if (trim_edges and nearby) else m["text"]
        if text.strip():
            kept.append({**m, "text": text})
    return kept


def finish(raw: list[dict], duration: float) -> dict:
    raw.sort(key=lambda r: r["start"])
    # Renumber other speakers by first appearance so "Speaker 1" talks first.
    order: dict = {}
    for seg in raw:
        if seg["speaker"] != ME and seg["speaker"] not in order:
            order[seg["speaker"]] = f"spk_{len(order)}"
    for seg in raw:
        if seg["speaker"] != ME:
            seg["speaker"] = order[seg["speaker"]]

    lines: list[dict] = []
    for seg in raw:
        last = lines[-1] if lines else None
        if (
            last
            and last["speaker"] == seg["speaker"]
            and seg["start"] - last["end"] <= MERGE_GAP_SECONDS
            and seg["end"] - last["start"] <= MAX_LINE_SECONDS
        ):
            last["text"] = f'{last["text"]} {seg["text"]}'
            last["end"] = seg["end"]
        else:
            lines.append(dict(seg))

    talk: dict[str, float] = {}
    for ln in lines:
        talk[ln["speaker"]] = talk.get(ln["speaker"], 0.0) + (ln["end"] - ln["start"])
    total = sum(talk.values()) or 1.0

    def key(sid: str):
        return -1 if sid == ME else int(sid.split("_")[1])

    speakers = {
        sid: {"name": "Me" if sid == ME else "", "share": round(100 * t / total)}
        for sid, t in sorted(talk.items(), key=lambda kv: key(kv[0]))
    }
    return {"duration": duration, "segments": lines, "speakers": speakers}


def transcribe(path: str, diarize_speakers: bool, progress: Progress, num_speakers: int | None = None) -> dict:
    """Returns {"duration", "segments": [{start, end, speaker, text}], "speakers": {...}}."""
    progress("Decoding audio", 0.02)
    stereo = diarize_speakers and channel_count(path) == 2

    if stereo:
        both = decode_audio(path, channels=2)
        mic, tab = both[0], both[1]
        duration = tab.shape[0] / SR
        mic_live = bool(mic.size) and float(np.sqrt(np.mean(mic ** 2))) > 1e-4
        leaky = False
        if mic_live:
            mic, leaky = suppress_echo(mic, tab)
        others = max(1, num_speakers - 1) if num_speakers and mic_live else num_speakers
        progress("Detecting speech", 0.04)
        tab_spans = speech_spans(tab)
        mic_spans = speech_spans(mic) if mic_live else []
        turns = diarize(tab, others, progress, 0.06, 0.35) if tab_spans else []
        tab_windows = group_windows(label_spans(tab_spans, turns))
        mic_windows = group_windows([(s, e, ME) for s, e in mic_spans])
        n_tab, n_mic = len(tab_windows), len(mic_windows)
        split = 0.35 + 0.65 * (n_tab / max(n_tab + n_mic, 1))
        theirs = recognize(tab, tab_windows, progress, 0.35, split, "Transcribing")
        mine = recognize(mic, mic_windows, progress, split, 1.0, "Transcribing")
        raw = theirs + drop_echo(mine, theirs, trim_edges=leaky)
    else:
        samples = decode_audio(path)
        duration = len(samples) / SR
        if duration < 0.3:
            return {"duration": duration, "segments": [], "speakers": {}}
        progress("Detecting speech", 0.04)
        spans = speech_spans(samples)
        turns = diarize(samples, num_speakers, progress, 0.06, 0.4) if diarize_speakers and spans else []
        windows = group_windows(label_spans(spans, turns))
        raw = recognize(samples, windows, progress, 0.4 if turns else 0.06, 1.0, "Transcribing")

    progress("Done", 1.0)
    return finish(raw, duration)
