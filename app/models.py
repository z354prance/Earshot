"""Downloads the speech models into /data/models on first start."""
import logging
import shutil
import tarfile
import threading
import urllib.request
from pathlib import Path

from . import config

log = logging.getLogger("earshot.models")

state = {"ready": False, "current": None, "progress": 0.0, "error": None}
_ready = threading.Event()


def wait_until_ready(timeout=None) -> bool:
    return _ready.wait(timeout)


def _present(spec) -> bool:
    p: Path = spec["path"]
    if spec["archive"]:
        return p.is_dir() and any(p.glob("*.onnx"))
    return p.is_file() and p.stat().st_size > 0


def download_file(url: str, dest: Path, on_progress=None) -> Path:
    """Download url to dest + ".part" and return that temp path. on_progress(frac) is called as it goes."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / (Path(url).name + ".part")
    log.info("Downloading %s", url)
    with urllib.request.urlopen(url, timeout=60) as resp, open(tmp, "wb") as out:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = resp.read(1 << 20)
            if not chunk:
                break
            out.write(chunk)
            done += len(chunk)
            if total and on_progress:
                on_progress(done / total)
    if total and done < total:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"Download of {Path(url).name} was cut short")
    return tmp


def _download(name: str, spec) -> None:
    url = spec["url"]
    state["current"] = spec["label"]
    state["progress"] = 0.0
    tmp = download_file(url, config.MODELS_DIR / Path(url).name, lambda f: state.__setitem__("progress", f))
    if spec["archive"]:
        log.info("Unpacking %s", spec["label"])
        with tarfile.open(tmp, "r:bz2") as tar:
            tar.extractall(config.MODELS_DIR, filter="data")
        tmp.unlink()
        # Drop the sample wavs some archives include; they're not needed.
        shutil.rmtree(spec["path"] / "test_wavs", ignore_errors=True)
    else:
        tmp.rename(spec["path"])


def ensure_models() -> None:
    config.MODELS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        for name, spec in config.MODELS.items():
            if not _present(spec):
                _download(name, spec)
        state.update(ready=True, current=None, progress=1.0, error=None)
        _ready.set()
        log.info("All models ready")
    except Exception as exc:  # noqa: BLE001
        log.exception("Model download failed")
        state["error"] = f"Model download failed: {exc}. Restart the container to retry."


def start_background_download() -> None:
    threading.Thread(target=ensure_models, name="model-download", daemon=True).start()
