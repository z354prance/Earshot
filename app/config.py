"""Runtime settings, all read from environment variables."""
import os
from pathlib import Path


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
MODELS_DIR = DATA_DIR / "models"
AUDIO_DIR = DATA_DIR / "audio"
DB_PATH = DATA_DIR / "earshot.db"

# CPU threads used by the speech models. Default: half the cores, at least 1.
THREADS = _int("THREADS", max(1, (os.cpu_count() or 2) // 2))

# Speaker labelling: lower threshold = more speakers found.
DIARIZATION_THRESHOLD = _float("DIARIZATION_THRESHOLD", 0.5)

# Audio is deleted this many hours after its transcription finishes; the
# transcript is kept. 0 = keep audio forever.
KEEP_AUDIO_HOURS = max(0.0, _float("KEEP_AUDIO_HOURS", 24))

# A recording that stops sending chunks for this long (tab closed, crash)
# is finalised and transcribed automatically.
STALE_RECORDING_MINUTES = _int("STALE_RECORDING_MINUTES", 3)

# Free the models' RAM after this many idle minutes (they reload in a few seconds).
UNLOAD_AFTER_MINUTES = _int("UNLOAD_AFTER_MINUTES", 5)

SAMPLE_RATE = 16000

# modified_beam_search is a little slower than greedy_search and a little more accurate.
DECODING = os.environ.get("DECODING", "modified_beam_search")
if DECODING not in ("modified_beam_search", "greedy_search"):
    DECODING = "modified_beam_search"

# ---------- AI summaries ----------
# Default for the Settings toggle: summarize meetings automatically after transcription.
SUMMARIES_DEFAULT = os.environ.get("SUMMARIES", "true").strip().lower() not in ("0", "false", "no", "off")
# Context window for the summary model, in tokens. Longer transcripts are summarized
# in parts and then combined. 16k fits about 75 minutes of talk in one pass.
SUMMARY_CONTEXT = max(4096, _int("SUMMARY_CONTEXT", 16384))
# Qwen3.5 4B (Apache-2.0), 4-bit. Any chat GGUF works here via SUMMARY_MODEL_URL.
SUMMARY_MODEL_URL = os.environ.get(
    "SUMMARY_MODEL_URL",
    "https://huggingface.co/unsloth/Qwen3.5-4B-GGUF/resolve/main/Qwen3.5-4B-Q4_K_M.gguf",
)
SUMMARY_MODEL_PATH = MODELS_DIR / "summary" / SUMMARY_MODEL_URL.rstrip("/").rsplit("/", 1)[-1]

RELEASES = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
# fp16 = most accurate (default). int8 = ~30% faster, very slightly less accurate.
_ASR_CHOICES = {
    "fp16": "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-fp16",
    "int8": "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8",
}
ASR_MODEL = _ASR_CHOICES.get(os.environ.get("MODEL_PRECISION", "fp16").lower(), _ASR_CHOICES["fp16"])
if os.environ.get("ASR_MODEL"):  # escape hatch: any sherpa-onnx NeMo transducer release name
    ASR_MODEL = os.environ["ASR_MODEL"]

MODELS = {
    "asr": {
        "url": f"{RELEASES}/asr-models/{ASR_MODEL}.tar.bz2",
        "archive": True,
        "path": MODELS_DIR / ASR_MODEL,
        "label": "Parakeet speech model",
    },
    "vad": {
        "url": f"{RELEASES}/asr-models/silero_vad.onnx",
        "archive": False,
        "path": MODELS_DIR / "silero_vad.onnx",
        "label": "Voice activity model",
    },
    "segmentation": {
        "url": f"{RELEASES}/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2",
        "archive": True,
        "path": MODELS_DIR / "sherpa-onnx-pyannote-segmentation-3-0",
        "label": "Speaker segmentation model",
    },
    "embedding": {
        # "recongition" is how the upstream release tag is spelled.
        "url": f"{RELEASES}/speaker-recongition-models/wespeaker_en_voxceleb_resnet34_LM.onnx",
        "archive": False,
        "path": MODELS_DIR / "wespeaker_en_voxceleb_resnet34_LM.onnx",
        "label": "Speaker embedding model",
    },
}


def asr_files() -> dict:
    base = MODELS["asr"]["path"]

    def pick(stem: str) -> str:
        for name in (f"{stem}.onnx", f"{stem}.fp16.onnx", f"{stem}.int8.onnx"):
            if (base / name).exists():
                return str(base / name)
        found = sorted(base.glob(f"{stem}*.onnx"))
        return str(found[0] if found else base / f"{stem}.onnx")

    return {
        "encoder": pick("encoder"),
        "decoder": pick("decoder"),
        "joiner": pick("joiner"),
        "tokens": str(base / "tokens.txt"),
    }


def segmentation_file() -> str:
    base = MODELS["segmentation"]["path"]
    for name in ("model.onnx", "model.int8.onnx"):
        if (base / name).exists():
            return str(base / name)
    return str(base / "model.onnx")
