"""A pool of recognizers so several people can dictate at once.

sherpa-onnx fixes the thread count when a recognizer is created, and one
instance decodes one recording at a time. So the pool holds several
instances: the first one big (up to four threads, the fastest answer for a
single person), the others small (two threads each: per core they get the
most work done). Together they use about as many threads as the machine has
physical cores (see plan_workers). Each instance holds its own copy of the
model, about 0.8 GB, so on a small machine the RAM sets the count.

Instances load on demand: when a request has to wait and the plan allows one
more, the next one starts loading in the background (about a second), and the
request takes whichever instance frees up or becomes ready first. Loading is
skipped while free RAM is short. Waiting requests are served first come,
first served.
"""
import ctypes
import io
import math
import os
import sys
import threading
import time
import wave
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from typing import List, Optional

import numpy as np

import core
import local_stt

# Measured on Windows/x64 with parakeet-primeline int8 (`python -m server bench`):
# a loaded instance takes ~710 MB; ONNX Runtime then keeps the working memory
# of the longest piece it has decoded: +110 MB after 9 s, +400 MB after 27 s,
# +1.7 GB after 81 s (and 81 s take 10.7 s instead of 3 x 1.5 s). So the pool
# decodes in pieces of at most CHUNK_S: an instance then stays at ~1.1-1.3 GB
# whatever the length, and long recordings decode in linear time.
CHUNK_S = 30
INSTANCE_MB = 1300
SYSTEM_RESERVE_MB = 1000  # left to the OS and the rest of the server when planning
MIN_FREE_MB = 1000        # no further instance is loaded while less RAM than this would stay free
PRIMARY_MAX_THREADS = 4   # one decode gains nothing from more (0.46 s at 4, 0.43 s at 8, 0.51 s at 16)
EXTRA_THREADS = 2         # per core, two-thread instances decode the most audio
WAIT_S = 30.0             # a request waits this long for a free recognizer, then fails
# Long recordings: pieces of about PIECE_S cut in pauses, a few at the same time.
# Measured (4-thread instances, 3 at once): 35 s in 0.6 s instead of 1.2 s,
# 5 min in 4.8 s instead of 10.9 s. More than three at once gained nothing.
PARALLEL_FROM_S = 20
PIECE_S = 15
PIECE_MAX_S = 45
PARALLEL_PARTS = 3


# ---------------------------------------------------------------------------
# The machine

def logical_cpus() -> int:
    try:
        return max(1, len(os.sched_getaffinity(0)))
    except (AttributeError, OSError):
        return max(1, os.cpu_count() or 1)


def physical_cores() -> int:
    """Cores without SMT siblings (a second hardware thread on the same core
    adds almost nothing to ONNX matrix work). On a VPS this is usually the
    vCPU count, as the hypervisor presents every vCPU as a core."""
    n = None
    try:
        if sys.platform == "win32":
            n = _win_physical_cores()
        elif sys.platform.startswith("linux"):
            cores, cur = set(), {}
            with open("/proc/cpuinfo") as f:
                for line in f:
                    if ":" in line:
                        k, v = (x.strip() for x in line.split(":", 1))
                        cur[k] = v
                    elif cur:
                        cores.add((cur.get("physical id"), cur.get("core id")))
                        cur = {}
            if cur:
                cores.add((cur.get("physical id"), cur.get("core id")))
            if cores and (None, None) not in cores:
                n = len(cores)
        elif sys.platform == "darwin":
            import subprocess
            n = int(subprocess.run(["sysctl", "-n", "hw.physicalcpu"], capture_output=True,
                                   text=True, timeout=2).stdout.strip())
    except Exception:
        n = None
    return max(1, min(n or logical_cpus(), logical_cpus()))


def _win_physical_cores() -> Optional[int]:
    k32 = ctypes.windll.kernel32
    size = ctypes.c_ulong(0)
    k32.GetLogicalProcessorInformationEx(0, None, ctypes.byref(size))   # 0 = RelationProcessorCore
    buf = ctypes.create_string_buffer(size.value)
    if not k32.GetLogicalProcessorInformationEx(0, buf, ctypes.byref(size)):
        return None
    count, off = 0, 0
    while off < size.value:
        entry_size = int.from_bytes(buf.raw[off + 4:off + 8], "little")   # {DWORD Relationship; DWORD Size; ...}
        if entry_size <= 0:
            break
        count += 1
        off += entry_size
    return count or None


class _MemStatus(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


def _meminfo() -> dict:
    out = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, _, v = line.partition(":")
            out[k] = int(v.split()[0]) // 1024     # kB -> MB
    return out


def _ram_mb(which: str) -> Optional[int]:
    """which: "total" or "available"."""
    try:
        if sys.platform == "win32":
            st = _MemStatus()
            st.dwLength = ctypes.sizeof(st)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return int((st.ullTotalPhys if which == "total" else st.ullAvailPhys) / 1e6)
        elif sys.platform.startswith("linux"):
            info = _meminfo()
            return info["MemTotal" if which == "total" else "MemAvailable"]
        if which == "total":
            return int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1e6)
    except Exception:
        pass
    return None


def total_ram_mb() -> int:
    return _ram_mb("total") or 4000


def available_ram_mb() -> Optional[int]:
    """RAM the system can still hand out, or None when unknown."""
    return _ram_mb("available")


def process_rss_mb() -> Optional[int]:
    """Resident memory of this process."""
    try:
        if sys.platform == "win32":
            from ctypes import wintypes

            class PMC(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + \
                           [(n, ctypes.c_size_t) for n in (
                               "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                               "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage",
                               "PagefileUsage", "PeakPagefileUsage")]
            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            k32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
            pmc = PMC()
            pmc.cb = ctypes.sizeof(pmc)
            if k32.K32GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
                return int(pmc.WorkingSetSize / 1e6)
        elif sys.platform.startswith("linux"):
            with open("/proc/self/status") as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        return int(line.split()[1]) // 1024
    except Exception:
        pass
    return None


def plan_workers(cores: int, ram_mb: int, instance_mb: int = INSTANCE_MB) -> List[int]:
    """Thread counts of the recognizer instances for this machine.

    cores: the threads to fill (see compute_threads; on a VPS its vCPUs).
    The first instance gets up to PRIMARY_MAX_THREADS, the rest two threads
    each (one on a 2-core machine) until the threads add up to the cores; the
    last one may go a little over, so two dictations at once on a 4-core VPS
    run side by side instead of queueing. The RAM caps the count: every
    instance needs instance_mb, and SYSTEM_RESERVE_MB stays for everything else.

        2 cores, 4 GB  -> [2, 1]           4 cores, 8 GB  -> [4, 2]
        8 cores, 16 GB -> [4, 2, 2, 2]     24 (16 cores, 32 threads), 47 GB -> [4] + 11 x [2]
    """
    cores = max(1, int(cores))
    sizes = [min(PRIMARY_MAX_THREADS, cores)]
    if cores < 2:
        return sizes
    extra = 1 if cores <= 2 else EXTRA_THREADS
    max_instances = max(1, (int(ram_mb) - SYSTEM_RESERVE_MB) // max(1, int(instance_mb)))
    while len(sizes) < max_instances and sum(sizes) <= cores:
        sizes.append(extra)
    return sizes


def compute_threads() -> int:
    """Threads worth filling: every physical core, plus half of the SMT
    siblings. Measured on a 16-core / 32-thread Ryzen: 12 instances (26
    threads) decode 20 % more than 8 (18 threads); beyond that the RAM grows
    faster than the throughput."""
    phys, logical = physical_cores(), logical_cpus()
    return phys + max(0, logical - phys) // 2


def default_plan() -> List[int]:
    return plan_workers(compute_threads(), total_ram_mb())


# ---------------------------------------------------------------------------
# Audio

def decode_audio(data: bytes) -> np.ndarray:
    """Bytes of an audio file -> int16 mono 16 kHz samples, shape (N, 1).

    WAV of any rate, width or channel count is read with the standard library;
    other formats (FLAC, OGG/Opus, MP3 with a recent libsndfile) through
    soundfile when it is installed.
    """
    try:
        with wave.open(io.BytesIO(data), "rb") as wf:
            rate, channels, width = wf.getframerate(), wf.getnchannels(), wf.getsampwidth()
            frames = wf.readframes(wf.getnframes())
        if width == 2:
            samples = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
        elif width == 1:
            samples = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128) / 128.0
        elif width == 4:
            samples = np.frombuffer(frames, dtype=np.int32).astype(np.float32) / 2147483648.0
        else:
            raise ValueError(f"unsupported WAV sample width {width}")
        if channels > 1:
            samples = samples.reshape(-1, channels).mean(axis=1)
    except (wave.Error, EOFError):
        samples, rate = _decode_other(data)
    if rate != core.SAMPLE_RATE and len(samples):
        n = int(round(len(samples) * core.SAMPLE_RATE / rate))
        samples = np.interp(np.linspace(0, len(samples) - 1, n), np.arange(len(samples)), samples)
    return (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16).reshape(-1, 1)


def _decode_other(data: bytes):
    """Non-WAV input (OGG/Opus from the phone's data-saving mode, FLAC, MP3):
    soundfile first; when libsndfile cannot read it (older VPS images lack
    Opus support), ffmpeg as the fallback. Returns (float32 mono samples, rate)."""
    errors = []
    try:
        import soundfile as sf
        try:
            samples, rate = sf.read(io.BytesIO(data), dtype="float32", always_2d=True)
            return samples.mean(axis=1), rate
        except Exception as e:          # soundfile.LibsndfileError, among others
            errors.append(f"soundfile: {e}")
    except ImportError:
        errors.append("soundfile not installed")
    import shutil
    import subprocess
    if shutil.which("ffmpeg"):
        # ffmpeg sniffs the container itself (OGG/Opus, FLAC, MP3, M4A).
        try:
            p = subprocess.run(
                ["ffmpeg", "-v", "error", "-i", "pipe:0", "-f", "s16le", "-ac", "1", "-ar", str(core.SAMPLE_RATE), "pipe:1"],
                input=data, capture_output=True, timeout=30,
            )
            if p.returncode == 0 and len(p.stdout) >= 2:
                return np.frombuffer(p.stdout, dtype=np.int16).astype(np.float32) / 32768.0, core.SAMPLE_RATE
            errors.append("ffmpeg: " + p.stderr.decode(errors="replace").strip()[:200])
        except (OSError, subprocess.SubprocessError) as e:
            errors.append(f"ffmpeg: {e}")
    raise ValueError("unsupported audio format (" + "; ".join(errors) + ")")


_shared = None
_shared_lock = threading.Lock()


def shared_pool(threads: int) -> "RecognizerPool":
    """The desktop app's one pool, for its own long dictations and the phone's
    requests. First the app's own recognizer; two more are loaded only when
    needed: two dictations overlap, or a long recording is decoded in pieces
    side by side. On a PC with cores to spare they get as many threads as the
    first one."""
    global _shared
    with _shared_lock:
        primary = local_stt.get_recognizer(threads)
        if _shared is None or _shared._instances[0] is not primary:
            spare = (physical_cores() - threads) // 2
            extra = [min(threads, max(s, spare)) for s in default_plan()[1:3]]
            _shared = RecognizerPool([threads] + extra, primary=primary)
        return _shared


class RecognizerPool:
    def __init__(self, sizes: Optional[List[int]] = None, primary=None, min_free_mb: int = MIN_FREE_MB,
                 instance_mb: int = INSTANCE_MB):
        """primary: an already loaded recognizer to use as the first instance;
        inside the desktop app that is its own, so the phone costs no second
        copy of the model. min_free_mb: no further instance is loaded while
        less than this would stay free (0: no check)."""
        self.sizes = list(sizes or default_plan())
        self.min_free_mb = min_free_mb
        self.instance_mb = instance_mb
        self._cv = threading.Condition()
        self._instances = []            # loaded or loading; index parallels self.sizes
        self._failed = set()            # indices whose model did not load
        self._busy = set()              # indices decoding right now
        self._queue = deque()           # tickets of waiting requests, served in order
        self._next_ticket = 0
        self._stop_growing = ""         # a load failed: no further instance is loaded
        self._low_ram = ""              # set while free RAM is too short for another one
        self._ram_checked_at = -1e9
        self.in_flight = 0
        self.waited_total = 0.0
        self.decodes = 0
        self.timeouts = 0
        self.avg_decode_s = None        # moving average of one decode, for Retry-After
        if primary is not None:
            self.sizes[0] = getattr(primary, "num_threads", self.sizes[0])
            self._adopt(primary)

    @property
    def capacity(self) -> int:
        """How many decodes can run at the same time once everything is loaded."""
        return len(self.sizes)

    # -- loading ------------------------------------------------------------

    def preload(self, count: int = 1) -> None:
        """Load the first `count` instances now and wait for them, so the first
        requests are not slowed by loading."""
        with self._cv:
            while len(self._instances) < min(count, len(self.sizes)):
                self._load_next()
            recs = list(self._instances)
        for r in recs:
            if hasattr(r, "wait_ready"):
                r.wait_ready()

    def _adopt(self, rec) -> None:
        idx = len(self._instances)
        self._instances.append(rec)
        if not rec.is_ready():
            threading.Thread(target=self._watch, args=(idx, rec), daemon=True,
                             name=f"recognizer-{idx}-load").start()

    def _watch(self, idx: int, rec) -> None:
        rec.wait_ready()
        with self._cv:
            if not rec.is_ready():
                self._failed.add(idx)
                self._stop_growing = f"recognizer {idx} failed to load"
                core.log.error("recognizer %d failed to load", idx)
            else:
                core.log.info("recognizer %d ready (%d threads)", idx, self.sizes[idx])
            self._cv.notify_all()

    def _load_next(self) -> None:
        idx = len(self._instances)
        core.log.info("recognizer %d: loading with %d threads", idx, self.sizes[idx])
        self._adopt(local_stt.LocalRecognizer(self.sizes[idx]))

    def _loading(self) -> int:
        return sum(1 for i, r in enumerate(self._instances) if i not in self._failed and not r.is_ready())

    def _may_grow(self) -> bool:
        if len(self._instances) >= len(self.sizes) or self._stop_growing:
            return False
        if self._instances and self.min_free_mb:
            now = time.monotonic()
            if now - self._ram_checked_at > 1.0:      # at most once a second
                self._ram_checked_at = now
                free = available_ram_mb()
                # Instances still loading have not taken their memory yet.
                short = free is not None and free - (self._loading() + 1) * self.instance_mb < self.min_free_mb
                if short and not self._low_ram:
                    core.log.warning("not loading recognizer %d: only %d MB RAM free", len(self._instances), free)
                self._low_ram = f"low RAM ({free} MB free)" if short else ""
            if self._low_ram:
                return False
        return True

    def _idle(self) -> Optional[int]:
        """Index of the first ready instance that is not busy (the big one first)."""
        for i, r in enumerate(self._instances):
            if i not in self._busy and i not in self._failed and r.is_ready():
                return i
        return None

    def _idle_count(self) -> int:
        return sum(1 for i, r in enumerate(self._instances)
                   if i not in self._busy and i not in self._failed and r.is_ready())

    # -- work ---------------------------------------------------------------

    def transcribe(self, audio: np.ndarray, timeout: Optional[float] = None) -> str:
        """Decode audio; waits up to `timeout` (WAIT_S) for a free recognizer,
        in order of arrival, then raises TimeoutError.

        A recording longer than PARALLEL_FROM_S is cut where the speaker
        pauses, and up to PARALLEL_PARTS of its pieces decode at the same
        time. Every piece takes its place in the queue like a request of its
        own, so one long recording does not hold up the others."""
        if len(audio) <= PARALLEL_FROM_S * local_stt.TARGET_SR:
            return self._transcribe_one(audio, timeout)
        samples = audio.reshape(-1)
        if samples.dtype != np.float32:
            samples = samples.astype(np.float32) / 32768.0
        pieces = []
        for piece in local_stt.split_at_pauses(samples, PIECE_S, PIECE_MAX_S):
            if len(piece) > PIECE_MAX_S * local_stt.TARGET_SR:      # nobody paused: cut by level
                pieces.extend(local_stt._split(piece, CHUNK_S))
            else:
                pieces.append(piece)
        if len(pieces) == 1:
            return self._transcribe_one(pieces[0], timeout)
        with ThreadPoolExecutor(min(PARALLEL_PARTS, len(pieces)), thread_name_prefix="piece") as ex:
            texts = list(ex.map(lambda p: self._transcribe_one(p, timeout), pieces))
        return " ".join(t for t in texts if t)

    def _transcribe_one(self, audio: np.ndarray, timeout: Optional[float] = None) -> str:
        t0 = time.monotonic()
        deadline = t0 + (WAIT_S if timeout is None else timeout)
        with self._cv:
            ticket = self._next_ticket
            self._next_ticket += 1
            self._queue.append(ticket)
            try:
                while True:
                    if self._queue[0] == ticket and (i := self._idle()) is not None:
                        break
                    # More requests waiting than instances idle or on their way: load one more.
                    if len(self._queue) > self._loading() + self._idle_count() and self._may_grow():
                        self._load_next()
                        continue
                    if not any(j not in self._failed for j in range(len(self._instances))) \
                            and not self._may_grow():
                        raise RuntimeError("no recognizer could be loaded: " + (self._stop_growing or "?"))
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        self.timeouts += 1
                        raise TimeoutError("all recognizers are busy")
                    self._cv.wait(remaining)
            finally:
                self._queue.remove(ticket)
                self._cv.notify_all()       # the next in line may go now
            rec = self._instances[i]
            self._busy.add(i)
            self.in_flight += 1
            self.waited_total += time.monotonic() - t0
        t1 = time.monotonic()
        try:
            return self._decode(rec, audio)
        finally:
            took = time.monotonic() - t1
            with self._cv:
                self._busy.discard(i)
                self.in_flight -= 1
                self.decodes += 1
                self.avg_decode_s = took if self.avg_decode_s is None else 0.8 * self.avg_decode_s + 0.2 * took
                self._cv.notify_all()

    @staticmethod
    def _decode(rec, audio: np.ndarray) -> str:
        """Long recordings in pieces of at most CHUNK_S, cut at quiet spots."""
        if len(audio) <= CHUNK_S * local_stt.TARGET_SR:
            return rec.transcribe(audio)
        samples = audio.reshape(-1)
        if samples.dtype != np.float32:
            samples = samples.astype(np.float32) / 32768.0
        texts = (rec.transcribe(piece) for piece in local_stt._split(samples, CHUNK_S))
        return " ".join(t for t in texts if t)

    def expected_wait_s(self, ahead: Optional[int] = None) -> float:
        """Rough time until a request arriving now would be done: the requests
        ahead of it spread over the instances, one decode each."""
        with self._cv:
            if ahead is None:
                ahead = len(self._queue) + len(self._busy)
            workers = max(1, len(self.sizes) - len(self._failed))
            per = self.avg_decode_s or 1.0
        return (math.floor(ahead / workers) + 1) * per

    def status(self) -> dict:
        with self._cv:
            ready = sum(1 for i, r in enumerate(self._instances) if i not in self._failed and r.is_ready())
            body = {
                "planned_threads": self.sizes,
                "total": len(self.sizes),
                "loaded": len(self._instances),
                "ready": ready,
                "loading": self._loading(),
                "busy": len(self._busy),
                "queued": len(self._queue),
                "decodes": self.decodes,
                "timeouts": self.timeouts,
                "avg_decode_s": round(self.avg_decode_s, 3) if self.avg_decode_s is not None else None,
            }
            if self._failed:
                body["failed"] = len(self._failed)
            if self._stop_growing or self._low_ram:
                body["not_growing"] = self._stop_growing or self._low_ram
            return body
