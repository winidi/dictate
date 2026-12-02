"""Local STT via sherpa-onnx + Parakeet (int8, CPU-only): parakeet-primeline
for German, or NVIDIA's Parakeet TDT 0.6B v3 for 25 European languages
(English, Polish, French … found by itself). Both are the same size and
speed; MODELS lists them, select() picks the one in use (config "model").

Offline transducer. Loads once at first use, warmed up so subsequent decodes
have consistent latency. Not thread-safe over a single recognizer instance —
we serialize decode calls with a lock; for single-user dictation that's fine.
"""
import os
import threading
from typing import Callable, Optional

import numpy as np

import core
from i18n import tr

# huggingface_hub warns on Windows that its cache cannot use symlinks; we
# download straight into MODEL_DIR, so the cache layout does not matter.
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
# Its progress bars go nowhere useful: the GUI watches the folder instead,
# and under pythonw.exe there is no console to draw them on (issue #20).
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
# The hub gives up after 10 s without data by default, which a slow link exceeds.
os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "60")

# Each revision is pinned, so users always get the exact bits we tested against.
MODELS = {
    "parakeet-primeline-int8": {
        "dir": "parakeet-primeline-onnx",
        "repo": "flozen1981/parakeet-primeline-onnx",
        "revision": "d548e25b9bfe559aa274f361892dc4ed5d64743a",
        "files": ["encoder.int8.onnx",
                  "encoder.int8.onnx.data",   # the 621 MB weight blob — MUST be next to encoder.int8.onnx
                  "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"],
        "bytes": 650_000_000,     # for the progress bar when the hub cannot be asked for the sizes
    },
    "parakeet-tdt-0.6b-v3-int8": {
        "dir": "parakeet-tdt-0.6b-v3-int8",
        "repo": "csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8",
        "revision": "ed5d745623472f97cfc2e6c2916ee248798fc5a8",
        "files": ["encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"],
        "bytes": 671_000_000,
    },
}
DEFAULT_MODEL = "parakeet-primeline-int8"
MULTILINGUAL_MODEL = "parakeet-tdt-0.6b-v3-int8"


def model_dir(model: str = "") -> "core.Path":
    return core.DATA_DIR / "models" / MODELS[_known(model)]["dir"]


def _known(model: str = "") -> str:
    model = model or _current
    return model if model in MODELS else DEFAULT_MODEL


def select(model: str) -> str:
    """Use this model from now on (an unknown name: the German one)."""
    global _current, MODEL_DIR, MODEL_REPO, MODEL_REVISION, MODEL_FILES, MODEL_BYTES
    _current = model if model in MODELS else DEFAULT_MODEL
    m = MODELS[_current]
    MODEL_DIR = model_dir(_current)
    MODEL_REPO, MODEL_REVISION, MODEL_FILES, MODEL_BYTES = m["repo"], m["revision"], m["files"], m["bytes"]
    return _current


_current = DEFAULT_MODEL
MODEL_DIR = MODEL_REPO = MODEL_REVISION = MODEL_FILES = MODEL_BYTES = None
select(DEFAULT_MODEL)
TARGET_SR = 16000
DEFAULT_THREADS = 4
TARGET_PEAK = 0.5   # quiet pieces are raised to this peak before decoding
MAX_GAIN = 30.0     # but never amplified more than this, so room noise stays noise


def model_installed(model: str = "") -> bool:
    model = _known(model)
    return all((model_dir(model) / f).exists() for f in MODELS[model]["files"])


def model_size_bytes(model: str = "") -> int:
    """Total size of the model files, from the hub; its "bytes" when offline."""
    m = MODELS[_known(model)]
    try:
        from huggingface_hub import HfApi
        infos = HfApi().get_paths_info(m["repo"], m["files"], revision=m["revision"])
        total = sum(getattr(i, "size", 0) or 0 for i in infos)
        return total or m["bytes"]
    except Exception:
        return m["bytes"]


def download_model(progress_cb: Optional[Callable[[str], None]] = None,
                   fraction_cb: Optional[Callable[[Optional[float]], None]] = None, model: str = "") -> None:
    """Download the pinned revision of the model ("" the one in use) from
    HuggingFace into its folder.

    Blocks. Raises RuntimeError on failure. `progress_cb(msg)` gets status
    lines with bytes, speed and time left; `fraction_cb(0..1 or None)` feeds a
    progress bar.
    """
    try:
        from huggingface_hub import snapshot_download
    except ImportError as e:
        raise RuntimeError(
            "huggingface_hub is not installed — run: pip install huggingface_hub"
        ) from e
    model = _known(model)
    m, folder = MODELS[model], model_dir(model)
    folder.mkdir(parents=True, exist_ok=True)
    if progress_cb:
        progress_cb(tr("Downloading model (~640 MB, one-time) ..."))
    meter = core.ProgressMeter(tr("Model"), progress_cb, fraction_cb)
    core.run_watching_folder(
        lambda: snapshot_download(
            repo_id=m["repo"],
            revision=m["revision"],
            local_dir=str(folder),
            allow_patterns=m["files"],
            etag_timeout=60,
        ),
        folder, model_size_bytes(model), meter,
    )
    if progress_cb:
        progress_cb(tr("Model downloaded."))


class LocalRecognizer:
    """Wraps sherpa_onnx.OfflineRecognizer with async load + warmup + decode lock."""

    def __init__(self, num_threads: int, model: str = ""):
        self.num_threads = num_threads
        self.model = _known(model)
        self._recognizer = None
        self._decode_lock = threading.Lock()
        self._ready = threading.Event()
        self._load_error: Optional[Exception] = None
        threading.Thread(target=self._load, daemon=True).start()

    def _load(self) -> None:
        try:
            import sherpa_onnx
            folder = model_dir(self.model)
            rec = sherpa_onnx.OfflineRecognizer.from_transducer(
                encoder=str(folder / "encoder.int8.onnx"),
                decoder=str(folder / "decoder.int8.onnx"),
                joiner=str(folder / "joiner.int8.onnx"),
                tokens=str(folder / "tokens.txt"),
                model_type="nemo_transducer",
                num_threads=self.num_threads,
                decoding_method="greedy_search",
            )
            # Warmup: two 1-second silences. First real decode is ~2x slower
            # without this, and the user is waiting on the first one.
            for _ in range(2):
                s = rec.create_stream()
                s.accept_waveform(TARGET_SR, np.zeros(TARGET_SR, dtype=np.float32))
                rec.decode_stream(s)
            self._recognizer = rec
        except Exception as e:
            self._load_error = e
        finally:
            self._ready.set()

    def is_ready(self) -> bool:
        return self._ready.is_set() and self._recognizer is not None

    def wait_ready(self, timeout: Optional[float] = None) -> bool:
        return self._ready.wait(timeout)

    def transcribe(self, audio: np.ndarray) -> str:
        """Take int16 mono 16 kHz audio (shape (N,) or (N, 1)), return text."""
        self._ready.wait()
        if self._recognizer is None:
            raise RuntimeError(f"local recognizer failed to load: {self._load_error}")
        if audio.ndim > 1:
            audio = audio.squeeze()
        # sherpa-onnx wants float32 in [-1, 1]
        if audio.dtype != np.float32:
            audio = audio.astype(np.float32) / 32768.0
        parts = []
        with self._decode_lock:
            for chunk in _split(audio):
                text = self._decode(chunk)
                # The model now and then returns nothing for a long piece that
                # clearly holds speech; shorter pieces of the same audio decode.
                if not text and len(chunk) > RETRY_CHUNK_S * TARGET_SR:
                    text = " ".join(t for t in map(self._decode, _split(chunk, RETRY_CHUNK_S)) if t)
                parts.append(text)
        return " ".join(p for p in parts if p)

    def _decode(self, chunk: np.ndarray) -> str:
        # Quiet input (speech around -45 dBFS, peak ~0.03) comes back empty
        # as a whole; the same audio raised to a peak of 0.5 decodes in full.
        peak = float(np.abs(chunk).max()) if len(chunk) else 0.0
        if 0.0 < peak < TARGET_PEAK:
            chunk = chunk * min(TARGET_PEAK / peak, MAX_GAIN)
        s = self._recognizer.create_stream()
        s.accept_waveform(TARGET_SR, chunk)
        self._recognizer.decode_stream(s)
        return s.result.text.strip()


# The encoder fails outright on more than 400 s of audio ("Attempting to
# broadcast an axis ...") and its memory grows quadratically before that
# (180 s ≈ 3.5 GB), so long dictations are decoded in pieces.
MAX_CHUNK_S = 90
RETRY_CHUNK_S = 20  # piece length for the second pass over a piece that came back empty
_SEARCH_S = 15      # look for a pause in the last part of each piece
_WIN_S = 0.4


def _split(audio: np.ndarray, max_s: float = MAX_CHUNK_S):
    """Yield pieces of at most max_s, cut at the quietest spot near the end."""
    search_s = min(_SEARCH_S, max_s / 2)
    max_n, search_n, win_n = (int(x * TARGET_SR) for x in (max_s, search_s, _WIN_S))
    while len(audio) > max_n:
        tail = audio[max_n - search_n:max_n]
        n_win = len(tail) // win_n
        energy = (tail[:n_win * win_n].reshape(n_win, win_n) ** 2).mean(axis=1)
        cut = max_n - search_n + int(energy.argmin()) * win_n + win_n // 2
        yield audio[:cut]
        audio = audio[cut:]
    yield audio


# Pauses: stretches that are quiet compared with the speech of the same
# recording. Measured with 35 s, 2 min and 5 min of dictation: pieces of about
# 15 s cut in such pauses decode with no more wrong words than one pass, and
# three recognizers side by side finish in under half the time.
_PAUSE_FRAME_S = 0.05
_PAUSE_MIN_S = 0.25
_PAUSE_LEVEL = 0.04     # of the 95th percentile of the frame levels


def pauses(audio: np.ndarray) -> list:
    """Sample positions in the middle of every pause of at least _PAUSE_MIN_S.
    audio: float32 or int16, one dimension."""
    frame = int(_PAUSE_FRAME_S * TARGET_SR)
    n = len(audio) // frame
    if n < 2:
        return []
    frames = audio[:n * frame].astype(np.float32).reshape(n, frame)
    rms = np.sqrt((frames ** 2).mean(axis=1))
    quiet = rms < _PAUSE_LEVEL * np.percentile(rms, 95)
    need = int(round(_PAUSE_MIN_S / _PAUSE_FRAME_S))
    out, start = [], None
    for i in range(n + 1):
        q = i < n and bool(quiet[i])
        if q and start is None:
            start = i
        elif not q and start is not None:
            if i - start >= need:
                out.append((start + i) // 2 * frame)
            start = None
    return out


def split_at_pauses(audio: np.ndarray, target_s: float = 15.0, max_s: float = 45.0) -> list:
    """Pieces of about target_s, cut only where the speaker pauses. A piece
    grows up to max_s to reach a pause; where there is none it stays as long
    as it is (the caller cuts those by level)."""
    marks = pauses(audio)
    lo, want, hi, rest = (int(x * TARGET_SR) for x in (4.0, target_s, max_s, 3.0))
    pieces, last = [], 0
    while len(audio) - last > want * 1.4:
        near = [p for p in marks if last + lo < p <= last + hi and len(audio) - p > rest]
        if not near:
            later = [p for p in marks if p > last + hi and len(audio) - p > rest]
            if not later:
                break
            near = later[:1]
        cut = min(near, key=lambda p: abs(p - last - want))
        pieces.append(audio[last:cut])
        last = cut
    pieces.append(audio[last:])
    return pieces


_instance: Optional[LocalRecognizer] = None
_instance_lock = threading.Lock()


def get_recognizer(num_threads: int = DEFAULT_THREADS) -> LocalRecognizer:
    """Get or (re)create the process-wide singleton.

    sherpa-onnx does not let us change num_threads on an existing recognizer,
    so a thread-count change drops the old one and builds a fresh one, and so
    does a change of the model in use (select). The caller pays the ~0.8 s
    load cost only when the setting actually changes.
    """
    global _instance
    with _instance_lock:
        if (_instance is None or _instance.num_threads != num_threads
                or getattr(_instance, "model", _current) != _current):
            _instance = LocalRecognizer(num_threads)        # the model in use (select)
        return _instance


def preload(num_threads: int = DEFAULT_THREADS) -> LocalRecognizer:
    """Kick off the model load in the background so the first real decode is fast."""
    return get_recognizer(num_threads)
