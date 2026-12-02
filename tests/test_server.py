import io
import os
import threading
import time
import wave

import numpy as np
import pytest

import core
from server import pool as pool_mod
from server.pool import RecognizerPool, decode_audio, plan_workers
from server.people import PeopleStore
from server.tokens import TokenStore

fastapi = pytest.importorskip("fastapi")
httpx = pytest.importorskip("httpx")


# --- planning ----------------------------------------------------------------

@pytest.mark.parametrize("cores, ram, expected", [
    (1, 1000, [1]),
    (1, 8000, [1]),
    (2, 2000, [2]),
    (2, 4000, [2, 1]),
    (4, 2000, [4]),
    (4, 4000, [4, 2]),
    (4, 8000, [4, 2]),                  # threads add up to the cores, plus one small instance
    (8, 16000, [4, 2, 2, 2]),
    (16, 47000, [4] + [2] * 7),
    (24, 47000, [4] + [2] * 11),        # this PC: 16 cores / 32 threads -> 24, 47 GB
    (16, 6000, [4, 2, 2]),              # the RAM sets the count
    (32, 64000, [4] + [2] * 15),
])
def test_plan_workers(cores, ram, expected):
    assert plan_workers(cores, ram) == expected


def test_default_plan_counts_half_the_smt_threads(monkeypatch):
    monkeypatch.setattr(pool_mod, "physical_cores", lambda: 16)
    monkeypatch.setattr(pool_mod, "logical_cpus", lambda: 32)
    monkeypatch.setattr(pool_mod, "total_ram_mb", lambda: 47000)
    assert pool_mod.compute_threads() == 24
    assert pool_mod.default_plan() == [4] + [2] * 11
    monkeypatch.setattr(pool_mod, "physical_cores", lambda: 4)      # a VPS: vCPUs look like cores
    monkeypatch.setattr(pool_mod, "logical_cpus", lambda: 4)
    monkeypatch.setattr(pool_mod, "total_ram_mb", lambda: 8000)
    assert pool_mod.default_plan() == [4, 2]


def test_plan_uses_the_instance_size():
    assert plan_workers(16, 10000, instance_mb=4000) == [4, 2]


def test_machine_probes_answer():
    assert pool_mod.physical_cores() >= 1 and pool_mod.logical_cpus() >= pool_mod.physical_cores()
    assert pool_mod.total_ram_mb() > 500
    free = pool_mod.available_ram_mb()
    assert free is None or 0 < free <= pool_mod.total_ram_mb()
    rss = pool_mod.process_rss_mb()
    assert rss is None or rss > 10


# --- audio -------------------------------------------------------------------

def wav_bytes(samples, rate, channels=1, width=2):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(width)
        wf.setframerate(rate)
        wf.writeframes(samples.tobytes())
    return buf.getvalue()


def test_decode_audio_passthrough_and_resample():
    tone = (np.sin(np.linspace(0, 200 * np.pi, 16000)) * 20000).astype(np.int16)
    out = decode_audio(wav_bytes(tone, 16000))
    assert out.shape == (16000, 1) and out.dtype == np.int16
    assert abs(int(out.max()) - 20000) < 50
    stereo = np.stack([tone, tone], axis=1).reshape(-1)
    out = decode_audio(wav_bytes(stereo, 16000, channels=2))
    assert out.shape == (16000, 1)
    out = decode_audio(wav_bytes(tone, 48000))     # 1 s at 48 kHz -> 1 s at 16 kHz
    assert abs(out.shape[0] - 16000 / 3) < 2


def test_decode_audio_rejects_garbage():
    with pytest.raises(ValueError):
        decode_audio(b"this is not audio")


# --- pool with fake recognizers ----------------------------------------------

class FakeRecognizer:
    created = []
    delay = 0.2

    def __init__(self, num_threads):
        self.num_threads = num_threads
        FakeRecognizer.created.append(num_threads)

    def is_ready(self):
        return True

    def transcribe(self, audio):
        time.sleep(self.delay)
        return f"t{self.num_threads}"


class SlowLoadingRecognizer(FakeRecognizer):
    """Ready only after `load_s`, like the real one (about a second)."""
    load_s = 0.3

    def __init__(self, num_threads):
        super().__init__(num_threads)
        self._ready = threading.Event()
        threading.Timer(self.load_s, self._ready.set).start()

    def is_ready(self):
        return self._ready.is_set()

    def wait_ready(self, timeout=None):
        return self._ready.wait(timeout)


@pytest.fixture
def fake_pool(monkeypatch):
    FakeRecognizer.created = []
    FakeRecognizer.delay = 0.2
    monkeypatch.setattr(pool_mod.local_stt, "LocalRecognizer", FakeRecognizer)
    return RecognizerPool([4, 2], min_free_mb=0)


def test_pool_hands_out_big_instance_first_then_smaller(fake_pool):
    audio = np.zeros((1600, 1), dtype=np.int16)
    results = []
    threads = [threading.Thread(target=lambda: results.append(fake_pool.transcribe(audio))) for _ in range(3)]
    t = time.monotonic()
    for x in threads:
        x.start()
        time.sleep(0.02)
    for x in threads:
        x.join()
    took = time.monotonic() - t
    assert sorted(results) == ["t2", "t4", "t4"]       # the third waited for a free one
    assert FakeRecognizer.created == [4, 2]           # created lazily, never more than planned
    assert 0.35 < took < 0.7
    assert fake_pool.status()["busy"] == 0


def test_pool_times_out_when_everything_is_busy(fake_pool, monkeypatch):
    monkeypatch.setattr(pool_mod, "WAIT_S", 0.05)
    audio = np.zeros((1600, 1), dtype=np.int16)
    blockers = [threading.Thread(target=fake_pool.transcribe, args=(audio,)) for _ in range(2)]
    for b in blockers:
        b.start()
    time.sleep(0.03)
    with pytest.raises(TimeoutError):
        fake_pool.transcribe(audio)
    for b in blockers:
        b.join()
    assert fake_pool.status()["timeouts"] == 1


def run_parallel(fn, n, stagger=0.0):
    out = []
    threads = [threading.Thread(target=lambda: out.append(fn())) for _ in range(n)]
    for x in threads:
        x.start()
        time.sleep(stagger)
    return threads, out


def test_pool_grows_under_load_and_uses_every_instance(monkeypatch):
    FakeRecognizer.created = []
    FakeRecognizer.delay = 0.3
    monkeypatch.setattr(pool_mod.local_stt, "LocalRecognizer", FakeRecognizer)
    pool = RecognizerPool([4, 2, 2, 2], min_free_mb=0)
    audio = np.zeros((1600, 1), dtype=np.int16)
    t = time.monotonic()
    threads, results = run_parallel(lambda: pool.transcribe(audio), 4)
    time.sleep(0.15)
    mid = pool.status()
    for x in threads:
        x.join()
    took = time.monotonic() - t
    assert mid["busy"] == 4 and mid["loaded"] == 4 and mid["queued"] == 0
    assert sorted(results) == ["t2", "t2", "t2", "t4"]
    assert took < 0.55                                  # side by side, not one after the other
    s = pool.status()
    assert s["busy"] == 0 and s["total"] == 4 and s["decodes"] == 4 and s["avg_decode_s"] > 0.2


def test_pool_queues_in_order_and_reports_it(fake_pool):
    audio = np.zeros((1600, 1), dtype=np.int16)
    order = []

    def one(i):
        fake_pool.transcribe(audio)
        order.append(i)

    threads = []
    for i in range(5):
        threads.append(threading.Thread(target=one, args=(i,)))
        threads[-1].start()
        time.sleep(0.02)
    time.sleep(0.05)
    s = fake_pool.status()
    assert s["busy"] == 2 and s["queued"] == 3
    assert fake_pool.expected_wait_s() >= 0.2
    for x in threads:
        x.join()
    assert order[:2] == [0, 1] and order[2:] == [2, 3, 4]   # first come, first served


def test_pool_takes_whatever_frees_up_first_while_one_loads(monkeypatch):
    """A request that triggers loading does not have to wait for that
    instance when an older one frees up sooner."""
    FakeRecognizer.created = []
    FakeRecognizer.delay = 0.1
    SlowLoadingRecognizer.load_s = 1.0
    monkeypatch.setattr(pool_mod.local_stt, "LocalRecognizer", SlowLoadingRecognizer)
    pool = RecognizerPool([4, 2], min_free_mb=0)
    pool.preload()                                      # instance 0, waits the second
    audio = np.zeros((1600, 1), dtype=np.int16)
    t = time.monotonic()
    threads, results = run_parallel(lambda: pool.transcribe(audio), 2, stagger=0.02)
    for x in threads:
        x.join()
    took = time.monotonic() - t
    assert results == ["t4", "t4"] and took < 0.5       # the second used instance 0 again
    assert pool.status()["loaded"] == 2                 # but the second one is on its way


def test_pool_does_not_load_more_when_ram_is_short(fake_pool, monkeypatch):
    monkeypatch.setattr(pool_mod, "available_ram_mb", lambda: 1200)
    fake_pool.min_free_mb = 1000
    audio = np.zeros((1600, 1), dtype=np.int16)
    threads, results = run_parallel(lambda: fake_pool.transcribe(audio), 2, stagger=0.02)
    for x in threads:
        x.join()
    assert FakeRecognizer.created == [4]                # the first one always loads
    assert "low RAM" in fake_pool.status()["not_growing"]
    monkeypatch.setattr(pool_mod, "available_ram_mb", lambda: 8000)
    fake_pool._ram_checked_at = -1e9
    threads, results = run_parallel(lambda: fake_pool.transcribe(audio), 2, stagger=0.02)
    for x in threads:
        x.join()
    assert FakeRecognizer.created == [4, 2]             # RAM back: it grows again
    assert "not_growing" not in fake_pool.status()


def test_pool_decodes_long_recordings_in_pieces(fake_pool, monkeypatch):
    seen = []
    FakeRecognizer.delay = 0.0
    monkeypatch.setattr(FakeRecognizer, "transcribe", lambda self, a: seen.append(len(a)) or "x")
    assert fake_pool.transcribe(np.zeros((16000 * 20, 1), dtype=np.int16)) == "x"
    assert seen == [16000 * 20]                         # short: as it is
    seen.clear()
    tone = (np.sin(np.arange(16000 * 75) / 5.0) * 8000).astype(np.int16).reshape(-1, 1)
    assert fake_pool.transcribe(tone) == " ".join(["x"] * len(seen))
    assert len(seen) >= 3 and max(seen) <= 16000 * pool_mod.CHUNK_S and sum(seen) == 16000 * 75


def test_pool_with_primary_uses_it_first(monkeypatch):
    FakeRecognizer.created = []
    FakeRecognizer.delay = 0.0
    monkeypatch.setattr(pool_mod.local_stt, "LocalRecognizer", FakeRecognizer)
    desktop = FakeRecognizer(3)
    pool = RecognizerPool([4, 2], primary=desktop, min_free_mb=0)
    assert pool.sizes == [3, 2] and pool.transcribe(np.zeros((1600, 1), dtype=np.int16)) == "t3"
    assert FakeRecognizer.created == [3]


# --- tokens ------------------------------------------------------------------

def test_token_store(tmp_path):
    store = TokenStore(tmp_path / "tokens.json")
    t1 = store.add("anna")
    t2 = store.add("anna")
    t3 = store.add("ben")
    assert t1.startswith("dk_") and t1 != t2
    assert store.lookup(t1) == "anna" and store.lookup(t3) == "ben"
    assert store.lookup("dk_nope") is None and store.lookup(None) is None
    assert store.names() == {"anna": 2, "ben": 1}
    assert store.remove("anna") == 2 and len(store) == 1
    if os.name != "nt":  # Windows has no Unix permission bits; AppData is per user
        assert oct((tmp_path / "tokens.json").stat().st_mode)[-3:] == "600"
    again = TokenStore(tmp_path / "tokens.json")
    assert again.lookup(t3) == "ben"


# --- the API -----------------------------------------------------------------

@pytest.fixture
def client(tmp_path, fake_pool):
    from server.app import create_app
    store = TokenStore(tmp_path / "tokens.json")
    token = store.add("anna")
    cfg = dict(core.DEFAULT_CONFIG, vocabulary="t4 -> vier", polish_enabled=False)
    from fastapi.testclient import TestClient
    app = create_app(cfg, store, fake_pool)
    return TestClient(app), token


def test_api_health_and_auth(client):
    c, token = client
    assert c.get("/health").json()["status"] == "ok"
    assert c.get("/api/tokens").status_code == 401
    assert c.get("/api/tokens", headers={"Authorization": "Bearer dk_wrong"}).status_code == 401
    r = c.get("/api/tokens", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200 and r.json() == {"tokens": [{"name": "anna"}], "bots": []}


def test_api_transcription_text_json_and_vocabulary(client):
    c, token = client
    FakeRecognizer.delay = 0.0
    audio = wav_bytes(np.zeros(16000, dtype=np.int16), 16000)
    auth = {"Authorization": f"Bearer {token}"}
    r = c.post("/v1/audio/transcriptions", headers=auth, files={"file": ("a.wav", audio, "audio/wav")},
               data={"model": "parakeet", "response_format": "text"})
    assert r.status_code == 200 and r.text == "vier"      # the fake says "t4", the vocabulary fixes it
    r = c.post("/v1/audio/transcriptions", headers=auth, files={"file": ("a.wav", audio, "audio/wav")},
               data={"response_format": "verbose_json"})
    body = r.json()
    assert body["text"] == "vier" and body["polished"] is False and abs(body["duration"] - 1.0) < 0.01
    r = c.post("/v1/audio/transcriptions", headers=auth, files={"file": ("a.bin", b"junk", "audio/wav")})
    assert r.status_code == 400
    r = c.post("/v1/audio/transcriptions", files={"file": ("a.wav", audio, "audio/wav")})
    assert r.status_code == 401


def test_api_modes(tmp_path, fake_pool):
    from fastapi.testclient import TestClient
    from server.app import create_app
    store = TokenStore(tmp_path / "tokens.json")
    token = store.add("anna")
    cfg = dict(core.DEFAULT_CONFIG, polish_enabled=False,
               polish_modes=[{"name": "Email", "instructions": "Write an email."}, {"name": " ", "instructions": "x"}])
    c = TestClient(create_app(cfg, store, fake_pool))
    assert c.get("/api/modes").status_code == 401
    body = c.get("/api/modes", headers={"Authorization": f"Bearer {token}"}).json()
    assert body == {"polish": False, "modes": [{"name": "Email", "instructions": "Write an email."}],
                    "languages": ["de"], "models": ["parakeet"], "edit": False, "context": True, "bot": False,
                    "bots": []}


def test_resolve_mode():
    from server.app import resolve_mode
    cfg = {"polish_modes": [{"name": "Email", "instructions": "Write an email."}]}
    assert resolve_mode(cfg, "email") == "Write an email."
    assert resolve_mode(cfg, "Be brief.") == "Be brief."
    assert resolve_mode(cfg, "") == ""


# --- phone support: notes, selection, language, per-token settings, usage ----

def test_build_messages_notes_come_before_window_rules():
    import polish
    cfg = dict(core.DEFAULT_CONFIG, polish_profiles=[{"match": "whatsapp", "instructions": "Server rule."}])
    msgs = polish.build_messages(cfg, "hallo", "com.whatsapp", "Chat", notes="Locker, Du.")
    user = msgs[1]["content"]
    assert "Notes for this destination: Locker, Du." in user
    assert user.index("Locker, Du.") < user.index("Server rule.")
    assert msgs[0]["content"].startswith("You are a dictation editor")


def test_build_messages_selection_is_edit_mode():
    import polish
    msgs = polish.build_messages(core.DEFAULT_CONFIG, "kürze das", "app", "t", selection="Ein sehr langer Absatz über nichts.")
    assert msgs[0]["content"].startswith("You are a text editor")
    assert "Selected text:\nEin sehr langer Absatz über nichts." in msgs[1]["content"]
    assert "Instruction (spoken): kürze das" in msgs[1]["content"]


class FakePolish:
    """Stands in for the polish module: records what it was asked and shortens."""
    calls = []
    delay = 0.0
    fail = False

    @staticmethod
    def polish(cfg, text, app="", title="", mode="", notes="", selection="", context_before="", context_after="",
               timeout=None):
        FakePolish.calls.append(dict(text=text, app=app, title=title, mode=mode, notes=notes, selection=selection,
                                     vocab=cfg.get("vocabulary"), context_before=context_before,
                                     context_after=context_after, timeout=timeout))
        time.sleep(FakePolish.delay)
        if FakePolish.fail:
            raise RuntimeError("model is still loading")
        if selection:
            return selection.split(".")[0] + "."      # "shorter text": the first sentence
        return text.upper()


@pytest.fixture
def polish_client(tmp_path, fake_pool, monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "polish", FakePolish)
    FakePolish.calls = []
    FakePolish.delay, FakePolish.fail = 0.0, False
    from server.app import create_app
    from server.usage import Usage
    store = TokenStore(tmp_path / "tokens.json")
    token = store.add("anna")
    cfg = dict(core.DEFAULT_CONFIG, vocabulary="", polish_enabled=True, polish_modes=[])
    from fastapi.testclient import TestClient
    app = create_app(cfg, store, fake_pool, Usage(tmp_path / "usage.json"))
    return TestClient(app), token, store, tmp_path


def test_api_selection_applies_instruction_to_text(polish_client):
    c, token, _, _ = polish_client
    FakeRecognizer.delay = 0.0
    audio = wav_bytes(np.zeros(16000, dtype=np.int16), 16000)
    auth = {"Authorization": f"Bearer {token}"}
    long = "Erster Satz mit viel Inhalt. Zweiter Satz. Dritter Satz."
    r = c.post("/v1/audio/transcriptions", headers=auth, files={"file": ("a.wav", audio, "audio/wav")},
               data={"response_format": "json", "selection": long})
    assert r.status_code == 200
    body = r.json()
    assert body["text"] == "Erster Satz mit viel Inhalt." and len(body["text"]) < len(long)
    assert body["polished"] is True
    assert FakePolish.calls[-1]["selection"] == long


def test_api_notes_reach_the_prompt(polish_client):
    c, token, _, _ = polish_client
    audio = wav_bytes(np.zeros(16000, dtype=np.int16), 16000)
    auth = {"Authorization": f"Bearer {token}"}
    r = c.post("/v1/audio/transcriptions", headers=auth, files={"file": ("a.wav", audio, "audio/wav")},
               data={"response_format": "json", "notes": "locker, Du", "app": "com.whatsapp"})
    assert r.status_code == 200
    assert FakePolish.calls[-1]["notes"] == "locker, Du"
    assert FakePolish.calls[-1]["app"] == "com.whatsapp"


def test_api_selection_without_polish_is_refused(client):
    c, token = client
    audio = wav_bytes(np.zeros(16000, dtype=np.int16), 16000)
    r = c.post("/v1/audio/transcriptions", headers={"Authorization": f"Bearer {token}"},
               files={"file": ("a.wav", audio, "audio/wav")}, data={"selection": "alt"})
    assert r.status_code == 422


def test_api_modes_reports_languages_and_models(polish_client):
    c, token, _, _ = polish_client
    body = c.get("/api/modes", headers={"Authorization": f"Bearer {token}"}).json()
    assert body["languages"] == ["de"] and body["models"] == ["parakeet"] and body["edit"] is True


def test_api_language_must_be_offered(client):
    c, token = client
    audio = wav_bytes(np.zeros(16000, dtype=np.int16), 16000)
    auth = {"Authorization": f"Bearer {token}"}
    ok = c.post("/v1/audio/transcriptions", headers=auth, files={"file": ("a.wav", audio, "audio/wav")}, data={"language": "de", "response_format": "verbose_json"})
    assert ok.status_code == 200 and ok.json()["language"] == "de"
    auto = c.post("/v1/audio/transcriptions", headers=auth, files={"file": ("a.wav", audio, "audio/wav")}, data={"language": "auto"})
    assert auto.status_code == 200
    bad = c.post("/v1/audio/transcriptions", headers=auth, files={"file": ("a.wav", audio, "audio/wav")}, data={"language": "fr"})
    assert bad.status_code == 400 and "fr" in bad.json()["detail"]


def test_per_token_vocabulary_and_notes(polish_client):
    c, token_anna, store, _ = polish_client
    token_ben = store.add("ben")
    assert store.set_setting("anna", "vocabulary", "t4 -> Anna-Vier") == 1
    assert store.set_setting("ben", "vocabulary", "t4 -> Ben-Vier") == 1
    assert store.set_setting("ben", "notes", "Immer Sie.") == 1
    assert store.settings(token_anna) == {"vocabulary": "t4 -> Anna-Vier"}
    assert store.settings("dk_nope") == {}
    audio = wav_bytes(np.zeros(16000, dtype=np.int16), 16000)
    ra = c.post("/v1/audio/transcriptions", headers={"Authorization": f"Bearer {token_anna}"},
                files={"file": ("a.wav", audio, "audio/wav")}, data={"response_format": "json", "polish": "0"})
    rb = c.post("/v1/audio/transcriptions", headers={"Authorization": f"Bearer {token_ben}"},
                files={"file": ("a.wav", audio, "audio/wav")}, data={"response_format": "json", "polish": "1", "notes": "kurz"})
    assert ra.json()["text"] == "Anna-Vier"
    assert rb.json()["text"] == "BEN-VIER"
    assert FakePolish.calls[-1]["notes"] == "kurz\nImmer Sie."
    assert "Ben-Vier" in FakePolish.calls[-1]["vocab"]
    # removing a setting
    assert store.set_setting("ben", "notes", "") == 1
    assert store.settings(token_ben) == {"vocabulary": "t4 -> Ben-Vier"}
    with pytest.raises(ValueError):
        store.set_setting("ben", "colour", "x")


def test_usage_counts_dictations_and_seconds(polish_client):
    c, token, _, tmp = polish_client
    from server.usage import Usage
    audio = wav_bytes(np.zeros(32000, dtype=np.int16), 16000)     # 2 s
    for _ in range(3):
        assert c.post("/v1/audio/transcriptions", headers={"Authorization": f"Bearer {token}"},
                      files={"file": ("a.wav", audio, "audio/wav")}, data={"polish": "0"}).status_code == 200
    u = Usage(tmp / "usage.json").summary()
    assert u == {"anna": {"dictations": 3, "seconds": 6.0, "words": 3, "last": time.strftime("%Y-%m-%d")}}


def test_usage_keeps_thirty_days(tmp_path):
    from server.usage import Usage
    u = Usage(tmp_path / "u.json")
    now = time.time()
    u.record("anna", 1.0, now=now - 40 * 86400)
    u.record("anna", 2.0, now=now - 5 * 86400)
    u.record("ben", 3.5, now=now)
    day = lambda back: time.strftime("%Y-%m-%d", time.localtime(now - back * 86400))
    assert u.summary(now=now) == {"anna": {"dictations": 1, "seconds": 2.0, "words": 0, "last": day(5)},
                                  "ben": {"dictations": 1, "seconds": 3.5, "words": 0, "last": day(0)}}
    assert Usage(tmp_path / "u.json").summary(now=now)["ben"]["seconds"] == 3.5


def test_decode_other_falls_back_to_ffmpeg(monkeypatch):
    """S.1: when soundfile is missing, OGG goes through ffmpeg (mocked here)."""
    import sys
    import subprocess
    monkeypatch.setitem(sys.modules, "soundfile", None)
    monkeypatch.setattr(pool_mod.shutil if hasattr(pool_mod, "shutil") else __import__("shutil"), "which", lambda name: "/usr/bin/ffmpeg")
    pcm = (np.ones(1600) * 1000).astype(np.int16).tobytes()

    def fake_run(cmd, input=None, capture_output=True, timeout=30):
        assert cmd[0] == "ffmpeg"
        if input[:4] != b"OggS":
            return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=b"Invalid data found when processing input")
        return subprocess.CompletedProcess(cmd, 0, stdout=pcm, stderr=b"")
    monkeypatch.setattr(subprocess, "run", fake_run)
    out = decode_audio(b"OggS" + b"\x00" * 100)
    assert out.shape == (1600, 1) and abs(int(out[0, 0]) - 1000) <= 1
    with pytest.raises(ValueError):
        decode_audio(b"\x00" * 50)        # no header anybody knows


# --- context around the cursor -------------------------------------------------

def test_api_context_fields_reach_the_polish_truncated(polish_client):
    c, token, _, _ = polish_client
    audio = wav_bytes(np.zeros(16000, dtype=np.int16), 16000)
    before = "x" * 2000 + "Liebe Grüße an Małgorzata"
    after = "ö" * 500
    r = c.post("/v1/audio/transcriptions", headers={"Authorization": f"Bearer {token}"},
               files={"file": ("a.wav", audio, "audio/wav")},
               data={"response_format": "json", "context_before": before, "context_after": after})
    assert r.status_code == 200 and r.json()["polished"] is True
    call = FakePolish.calls[-1]
    assert call["context_before"] == before[-1500:] and call["context_before"].endswith("Małgorzata")
    assert call["context_after"] == "ö" * 300


def test_api_context_without_polish_capitalises_a_sentence_start(client):
    c, token = client
    FakeRecognizer.delay = 0.0
    audio = wav_bytes(np.zeros(16000, dtype=np.int16), 16000)
    auth = {"Authorization": f"Bearer {token}"}

    def say(**data):
        return c.post("/v1/audio/transcriptions", headers=auth,
                      files={"file": ("a.wav", audio, "audio/wav")}, data=data).text

    assert say() == "vier"                                   # nothing sent: as before
    assert say(context_before="Das ist gut. ") == "Vier"     # a new sentence
    assert say(context_before="Hallo,\n") == "Vier"
    assert say(context_before="Ich habe") == "vier"          # mid-sentence: unchanged


def test_build_messages_with_context():
    import polish
    cfg = dict(core.DEFAULT_CONFIG, vocabulary="Parakeet")
    msgs = polish.build_messages(cfg, "joana kommt auch", "", "",
                                 context_before="Treffen mit Joanna und Grzegorz. Wir sehen uns am",
                                 context_after=" Freitag.")
    system, user = msgs[0]["content"], msgs[1]["content"]
    assert "Treffen mit Joanna und Grzegorz. Wir sehen uns am Freitag." in system
    assert "- Parakeet" in system and "- Joanna" in system and "- Grzegorz" in system
    assert 'Dictation (it goes right after "…Grzegorz. Wir sehen uns am" and continues it): joana kommt auch' in user
    plain = polish.build_messages(cfg, "hallo", "", "")
    assert "Text already in the field" not in plain[0]["content"] and "Dictation: hallo" in plain[1]["content"]


def test_context_terms_are_names_not_sentence_starts():
    import polish
    terms = polish.context_terms("Hallo Frau Grzeszczyk,\n\nvielen Dank. Das Angebot von Kowalczyk ist gut. ÄRGER")
    # newest first; "Hallo" and "Das" start sentences, German nouns count like names
    assert terms == ["Kowalczyk", "Angebot", "Dank", "Grzeszczyk", "Frau"]


@pytest.mark.parametrize("out, before, raw, after, expected", [
    # the model wrote the field's text again, corrected
    ("Hey Alter, wie läuft's? Ich bin gerade im Zug.", "hey alter, wie läuft's? ich bin grad", "im zug", "", "im Zug."),
    ("Ich komme morgen aber erst gegen Mittag.", "Ich komme morgen", "aber erst gegen mittag", "", "aber erst gegen Mittag."),
    # ... and the text after the cursor
    ("Ich sage Gregor und Małgorzata Bescheid.", "Treffen am Freitag. Ich sage", "gregor und malgoschata", " Bescheid.",
     "Gregor und Małgorzata"),
    # the speaker really began with the field's last word
    ("Morgen passt gut.", "Wann passt es dir? Morgen", "morgen passt gut", "", "Morgen passt gut."),
    # nothing repeated
    ("Ihre schnelle Antwort.", "vielen Dank für", "ihre schnelle antwort", "", "Ihre schnelle Antwort."),
    # only repeats: nothing new left
    ("Treffen am Freitag. Ich sage Bescheid.", "Treffen am Freitag. Ich sage", "gregor", " Bescheid.", ""),
])
def test_strip_echo(out, before, raw, after, expected):
    import polish
    assert polish.strip_echo(out, before, raw, after) == expected


def test_match_names_and_leading_break():
    import polish
    assert polish.match_names("Joana und joana kommen.", ["Joanna"]) == "Joanna und joana kommen."
    assert polish.match_names("Termine am Montag.", ["Termin"]) == "Termine am Montag."
    assert polish.keep_leading_break("Neuer Absatz\nIch finde das teuer.", "neuer absatz ich finde das teuer") \
        == "\n\nIch finde das teuer."
    assert polish.keep_leading_break("Ich finde das teuer.", "neue Zeile ich finde das teuer") == "\nIch finde das teuer."
    assert polish.keep_leading_break("Ich finde das teuer.", "ich finde das teuer") == "Ich finde das teuer."


def test_fit_to_context():
    assert core.fit_to_context("aber gern", "Ja.") == "Aber gern"
    assert core.fit_to_context("aber gern", "Ja,") == "aber gern"
    assert core.fit_to_context("iPhone kaufen", "Morgen:") == "iPhone kaufen"
    assert core.fit_to_context("", "x.") == ""


# --- load: admission, per-token limit, responsiveness, polish slots ------------

def _app(tmp_path, pool, cfg=None, n_tokens=2, **kw):
    from fastapi.testclient import TestClient

    from server.app import create_app
    from server.usage import Usage
    store = TokenStore(tmp_path / "tokens.json")
    tokens = [store.add(f"p{i}") for i in range(n_tokens)]
    cfg = cfg or dict(core.DEFAULT_CONFIG, vocabulary="", polish_enabled=False)
    app = create_app(cfg, store, pool, Usage(tmp_path / "usage.json"), **kw)
    return TestClient(app), tokens


def _post(c, token, polish=None):
    audio = wav_bytes(np.zeros(16000, dtype=np.int16), 16000)
    data = {"response_format": "json"}
    if polish is not None:
        data["polish"] = polish
    return c.post("/v1/audio/transcriptions", headers={"Authorization": f"Bearer {token}"},
                  files={"file": ("a.wav", audio, "audio/wav")}, data=data)


def test_health_reports_queue_pool_and_polish_slots(client):
    c, _ = client
    body = c.get("/health").json()
    assert body["pool"]["total"] == 2 and body["pool"]["busy"] == 0 and body["pool"]["queued"] == 0
    q = body["queue"]
    assert q["length"] == 0 and q["inside"] == 0 and q["capacity"] == 2 + 8 and q["per_token_limit"] == 2
    assert body["polish_slots"]["total"] == 2 and body["polish_slots"]["busy"] == 0
    assert body["polish"] is False


def test_health_answers_while_transcriptions_run(tmp_path, fake_pool):
    """The heavy work runs in worker threads: /health and /api/* do not wait for it."""
    FakeRecognizer.delay = 0.6
    c, tokens = _app(tmp_path, fake_pool, n_tokens=4)
    with c:
        results = []
        threads = [threading.Thread(target=lambda t=t: results.append(_post(c, t).status_code)) for t in tokens]
        for x in threads:
            x.start()
        time.sleep(0.25)
        t = time.monotonic()
        body = c.get("/health").json()
        r = c.get("/api/tokens", headers={"Authorization": f"Bearer {tokens[0]}"})
        took = time.monotonic() - t
        assert took < 0.3 and r.status_code == 200
        assert body["pool"]["busy"] == 2 and body["queue"]["length"] == 2 and body["queue"]["inside"] == 4
        for x in threads:
            x.join()
    assert results == [200] * 4


def test_full_queue_answers_503_with_retry_after(tmp_path, fake_pool):
    FakeRecognizer.delay = 0.5
    c, tokens = _app(tmp_path, fake_pool, n_tokens=4, queue=1)       # 2 recognizers + 1 waiting
    with c:
        results = {}
        threads = [threading.Thread(target=lambda t=t: results.__setitem__(t, _post(c, t))) for t in tokens[:3]]
        for x in threads:
            x.start()
            time.sleep(0.03)
        time.sleep(0.1)
        r = _post(c, tokens[3])
        assert r.status_code == 503 and 1 <= int(r.headers["Retry-After"]) <= 30
        for x in threads:
            x.join()
        assert all(v.status_code == 200 for v in results.values())
        assert _post(c, tokens[3]).status_code == 200                 # room again
        q = c.get("/health").json()["queue"]
        assert q["rejected_busy"] == 1 and q["inside"] == 0 and q["accepted"] == 4


def test_one_token_cannot_take_every_place(tmp_path, fake_pool):
    FakeRecognizer.delay = 0.4
    c, tokens = _app(tmp_path, fake_pool, n_tokens=2, per_token=1)
    with c:
        first = []
        x = threading.Thread(target=lambda: first.append(_post(c, tokens[0])))
        x.start()
        time.sleep(0.1)
        r = _post(c, tokens[0])                                        # the same person again
        assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1
        assert _post(c, tokens[1]).status_code == 200                  # someone else gets in
        x.join()
        assert first[0].status_code == 200
        assert c.get("/health").json()["queue"]["rejected_per_token"] == 1


def test_bad_audio_frees_its_place(tmp_path, fake_pool):
    c, tokens = _app(tmp_path, fake_pool, n_tokens=1, queue=0, per_token=1)
    r = c.post("/v1/audio/transcriptions", headers={"Authorization": f"Bearer {tokens[0]}"},
               files={"file": ("a.bin", b"junk", "audio/wav")})
    assert r.status_code == 400
    assert c.get("/health").json()["queue"]["inside"] == 0
    FakeRecognizer.delay = 0.0
    assert _post(c, tokens[0]).status_code == 200


def test_polish_falls_back_to_raw_text_when_the_slots_are_busy(tmp_path, fake_pool, monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "polish", FakePolish)
    FakePolish.calls, FakePolish.delay, FakePolish.fail = [], 0.6, False
    FakeRecognizer.delay = 0.0
    cfg = dict(core.DEFAULT_CONFIG, vocabulary="", polish_enabled=True, polish_modes=[], polish_timeout=1.0)
    c, tokens = _app(tmp_path, fake_pool, cfg=cfg, n_tokens=2, polish_slots=1)
    with c:
        first = []
        x = threading.Thread(target=lambda: first.append(_post(c, tokens[0], "1")))
        x.start()
        time.sleep(0.15)
        assert c.get("/health").json()["polish_slots"]["busy"] == 1
        t = time.monotonic()
        r = _post(c, tokens[1], "1")
        assert time.monotonic() - t < 0.5                              # did not wait for the slot
        body = r.json()
        assert r.status_code == 200 and body["polished"] is False and body["polish_skipped"] == "busy"
        assert body["text"] == "t4" or body["text"] == "t2"
        x.join()
        assert first[0].json()["polished"] is True and first[0].json()["text"] in ("T4", "T2")
        assert 0 < FakePolish.calls[0]["timeout"] <= 1.0               # the model gets what is left
        slots = c.get("/health").json()["polish_slots"]
        assert slots["skipped_busy"] == 1 and slots["done"] == 1 and slots["busy"] == 0


def test_polish_failure_gives_raw_text(polish_client):
    c, token, _, _ = polish_client
    FakeRecognizer.delay = 0.0
    FakePolish.fail = True
    body = _post(c, token, "1").json()
    assert body["polished"] is False and body["polish_skipped"] == "error" and body["text"] == "t4"


def test_example_modes_carry_the_names_of_the_pcs_language():
    """The phone's ring reads like the PC's: German names on a German PC, and
    the English names a phone may still hold keep working."""
    import i18n
    from server import app as server_app
    cfg = {"polish_modes": None}
    old = i18n.current_language() if hasattr(i18n, "current_language") else None
    try:
        i18n.set_language("de")
        names = [m["name"] for m in server_app.server_modes(cfg)]
        assert names == ["Englisch", "E-Mail", "Kurznachricht"]
        for name in ("Kurznachricht", "Short message", "e-mail", "Email"):
            assert server_app.resolve_mode(cfg, name).startswith("Write")
        assert server_app.resolve_mode(cfg, "Englisch") == server_app.resolve_mode(cfg, "English")
        i18n.set_language("en")
        assert [m["name"] for m in server_app.server_modes(cfg)] == ["English", "Email", "Short message"]
        own = {"polish_modes": [{"name": "Brief", "instructions": "Write a letter."}]}
        assert server_app.server_modes(own) == own["polish_modes"] and server_app.resolve_mode(own, "brief") == "Write a letter."
    finally:
        i18n.set_language(old or "auto")


# --- long recordings: pieces cut in pauses, decoded side by side ---------------

def _speech_with_pauses(seconds=60, every=5.0, pause=0.4):
    audio = (np.sin(np.arange(16000 * seconds) / 5.0) * 8000).astype(np.int16)
    for k in range(1, int(seconds / every)):
        a = int(k * every * 16000)
        audio[a:a + int(pause * 16000)] = 0
    return audio


def test_split_at_pauses_cuts_only_in_silence():
    audio = _speech_with_pauses()
    pieces = pool_mod.local_stt.split_at_pauses(audio, 15.0, 45.0)
    assert sum(len(p) for p in pieces) == len(audio) and len(pieces) == 4
    pos = 0
    for p in pieces[:-1]:
        pos += len(p)
        assert not audio[pos - 800:pos + 800].any()         # the cut lies inside a pause


def test_split_at_pauses_leaves_speech_without_pauses_whole():
    tone = (np.sin(np.arange(16000 * 50) / 5.0) * 8000).astype(np.int16)
    assert [len(p) for p in pool_mod.local_stt.split_at_pauses(tone)] == [16000 * 50]


def test_pool_decodes_a_long_recording_side_by_side_and_in_order(monkeypatch):
    FakeRecognizer.created = []
    monkeypatch.setattr(pool_mod.local_stt, "LocalRecognizer", FakeRecognizer)
    running, peak, lock = [0], [0], threading.Lock()

    def transcribe(self, a):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.2)
        with lock:
            running[0] -= 1
        return str(int(np.argmax(np.abs(a) > 0.9)))        # where this piece's marker sits

    monkeypatch.setattr(FakeRecognizer, "transcribe", transcribe)
    audio = _speech_with_pauses().astype(np.float32) / 32768.0
    marks = []
    for k in range(4):                                      # one loud sample early in each quarter
        audio[k * 15 * 16000 + 16000 + k] = 1.0
        marks.append(str(16000 + k))
    pool = RecognizerPool([4, 2, 2, 2], min_free_mb=0)
    t = time.monotonic()
    text = pool.transcribe(audio.reshape(-1, 1))
    took = time.monotonic() - t
    assert len(text.split()) == 4 and [w[-1] for w in text.split()] == ["0", "1", "2", "3"]
    assert peak[0] == pool_mod.PARALLEL_PARTS and took < 0.75


def test_long_dictation_on_the_pc_goes_through_the_shared_pool(monkeypatch):
    import core
    FakeRecognizer.created = []
    monkeypatch.setattr(pool_mod.local_stt, "LocalRecognizer", FakeRecognizer)
    monkeypatch.setattr(pool_mod.local_stt, "_instance", None)
    monkeypatch.setattr(pool_mod, "_shared", None)
    monkeypatch.setattr(FakeRecognizer, "transcribe", lambda self, a: "x")
    cfg = {"provider": "parakeet_local", "local_stt_num_threads": 4}
    assert core.transcribe(_speech_with_pauses(10).reshape(-1, 1), cfg) == "x"
    assert pool_mod._shared is None                         # short: the one recognizer, as before
    assert core.transcribe(_speech_with_pauses(60).reshape(-1, 1), cfg) == "x x x x"
    assert pool_mod._shared.sizes[0] == 4 and pool_mod._shared._instances[0] is pool_mod.local_stt.get_recognizer(4)


# --- other PCs use the workstation's model and bot ------------------------------------

class FakeModel:
    seen = []

    def wait_ready(self, timeout=None):
        return True

    def chat(self, messages, max_tokens, timeout):
        FakeModel.seen.append((messages, max_tokens))
        return "Sauberer Text."


def test_the_workstation_model_serves_other_pcs(polish_client, monkeypatch):
    c, token, store, _ = polish_client
    monkeypatch.setattr(FakePolish, "get_server", staticmethod(lambda cfg: FakeModel()), raising=False)
    FakeModel.seen = []
    auth = {"Authorization": f"Bearer {token}"}
    assert c.get("/llm/v1/models").status_code == 401                     # only with a device token
    assert c.get("/llm/v1/models", headers=auth).json()["data"][0]["id"] == "workstation"
    r = c.post("/llm/v1/chat/completions", headers=auth,
               json={"messages": [{"role": "user", "content": "äh sauber"}], "max_tokens": 99999})
    assert r.status_code == 200 and r.json()["choices"][0]["message"]["content"] == "Sauberer Text."
    assert FakeModel.seen == [([{"role": "user", "content": "äh sauber"}], 8192)]
    assert c.post("/llm/v1/chat/completions", headers=auth, json={"messages": []}).status_code == 400


def test_without_written_text_the_model_is_not_offered(client):
    c, token = client
    assert c.get("/llm/v1/models", headers={"Authorization": f"Bearer {token}"}).status_code == 404


def test_the_workstation_bot_is_passed_through_as_it_streams(tmp_path, fake_pool):
    import json as _json
    import threading as _threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from fastapi.testclient import TestClient

    from server.app import create_app
    seen = []

    class Bot(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = _json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.headers.get("Authorization"), body))
            if body.get("fail"):
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"error": {"message": "unknown field"}}')
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b'event: hermes.tool.progress\ndata: {"status": "running", "label": "x"}\n\n')
            self.wfile.write('data: {"choices": [{"delta": {"content": "Grüße"}}]}\n\n'.encode())
            self.wfile.write(b"data: [DONE]\n\n")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Bot)
    _threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        store = TokenStore(tmp_path / "tokens.json")
        token = store.add("laptop")
        cfg = dict(core.DEFAULT_CONFIG, bot_url=f"http://127.0.0.1:{srv.server_port}/v1",
                   bot_key="hermes-key", bot_model="qwen")
        people = PeopleStore(tmp_path / "people.json")
        people.set("laptop", {"bot": "workstation"})          # the owner's own laptop
        c = TestClient(create_app(cfg, store, fake_pool, people=people))
        auth = {"Authorization": f"Bearer {token}"}
        assert c.post("/v1/chat/completions", json={"messages": []}).status_code == 401
        r = c.post("/v1/chat/completions", headers=auth,
                   json={"model": "whatever", "stream": True, "messages": [{"role": "user", "content": "Hallo"}]})
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        assert "hermes.tool.progress" in r.text and "Grüße" in r.text
        # The workstation's key and model go to the bot, not the PC's.
        assert seen[0][0] == "Bearer hermes-key" and seen[0][1]["model"] == "qwen"
        # The bot's refusal reaches the PC as it is (its retry logic needs the status).
        r = c.post("/v1/chat/completions", headers=auth, json={"fail": True, "messages": []})
        assert r.status_code == 400 and "unknown field" in r.text
        assert c.get("/api/modes", headers=auth).json()["bot"] is True
        # No bot on the workstation: a clear 404.
        c2 = TestClient(create_app(dict(core.DEFAULT_CONFIG), store, fake_pool,
                                   people=PeopleStore(tmp_path / "people.json")))
        assert c2.post("/v1/chat/completions", headers=auth, json={"messages": []}).status_code == 404
    finally:
        srv.shutdown()


def test_when_the_phone_hangs_up_the_bot_is_hung_up_on_too(tmp_path, fake_pool):
    """The card closed while the bot was still answering: the PC drops its
    line to the bot at once (Hermes ends its turn when its stream breaks),
    instead of reading on until the bot is done. Real sockets: TestClient
    cannot hang up halfway."""
    import socket as _socket
    import threading as _threading
    import time as _time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import requests
    import uvicorn

    from server.app import create_app
    broke, writes = _threading.Event(), []

    class Bot(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"                   # chunked, piece by piece, as Hermes streams

        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            try:
                for i in range(100):                   # 30 s of answer, a piece every 0.3 s
                    piece = f'data: {{"choices": [{{"delta": {{"content": "{i} "}}}}]}}\n\n'.encode()
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(piece), piece))
                    self.wfile.flush()
                    writes.append(_time.monotonic())
                    _time.sleep(0.3)
            except OSError:
                broke.set()

    bot = ThreadingHTTPServer(("127.0.0.1", 0), Bot)
    _threading.Thread(target=bot.serve_forever, daemon=True).start()
    store = TokenStore(tmp_path / "tokens.json")
    token = store.add("phone")
    cfg = dict(core.DEFAULT_CONFIG, bot_url=f"http://127.0.0.1:{bot.server_port}/v1")
    people = PeopleStore(tmp_path / "people.json")
    people.set("phone", {"bot": "workstation"})
    sock = _socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(cfg, store, fake_pool, people=people), log_level="warning"))
    _threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True).start()
    try:
        for _ in range(100):
            if server.started:
                break
            _time.sleep(0.05)
        r = requests.post(f"http://127.0.0.1:{port}/v1/chat/completions", stream=True, timeout=10,
                          headers={"Authorization": f"Bearer {token}"},
                          json={"stream": True, "messages": [{"role": "user", "content": "Hallo"}]})
        assert r.status_code == 200
        next(r.iter_content(chunk_size=None))           # the answer has begun ...
        r.close()                                       # ... and the phone hangs up
        hung_up = _time.monotonic()
        assert broke.wait(5), f"the bot was still asked after the phone hung up ({len(writes)} pieces)"
        assert writes[-1] - hung_up < 3
    finally:
        server.should_exit = True
        bot.shutdown()


def test_each_person_reaches_their_own_bot(tmp_path, fake_pool):
    """A person with their own bot (a Hermes profile) reaches only that one,
    with its key; one without a bot gets none; everyone else the workstation's."""
    import json as _json
    import threading as _threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from fastapi.testclient import TestClient

    from server.app import create_app
    seen = []

    class Bot(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            _json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, self.headers.get("Authorization")))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            if self.path.endswith("/responses"):
                self.send_header("X-Hermes-Session-Id", "sess-" + self.path.split("/")[2])
            self.end_headers()
            self.wfile.write(b'{"choices": [{"message": {"content": "ok"}}]}')

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Bot)
    _threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{srv.server_port}"
        store = TokenStore(tmp_path / "tokens.json")
        owner, anna, guest = store.add("Owner PC"), store.add("Anna"), store.add("Guest")
        new = store.add("New tablet")
        people = PeopleStore(tmp_path / "people.json")
        people.set("Owner PC", {"bot": "workstation"})
        people.set("Anna", {"bot": "own", "url": base + "/p/anna/v1", "key": "anna-key"})
        people.set("Guest", {"bot": "none"})
        cfg = dict(core.DEFAULT_CONFIG, bot_url=base + "/v1", bot_key="owner-key")
        c = TestClient(create_app(cfg, store, fake_pool, people=people))
        ask = lambda t: c.post("/v1/chat/completions", headers={"Authorization": f"Bearer {t}"},  # noqa: E731
                               json={"messages": [{"role": "user", "content": "Termine?"}]})
        assert ask(anna).status_code == 200 and seen[-1] == ("/p/anna/v1/chat/completions", "Bearer anna-key")
        # The Responses API (tool results, cards) goes the same way.
        r = c.post("/v1/responses", headers={"Authorization": f"Bearer {anna}"}, json={"input": []})
        assert r.status_code == 200 and seen[-1] == ("/p/anna/v1/responses", "Bearer anna-key")
        # Hermes' session and its profile come along, for "Continue in terminal".
        assert (r.headers["X-Hermes-Session-Id"], r.headers["X-Brepper-Hermes-Profile"]) == ("sess-anna", "anna")
        r = c.post("/v1/responses", headers={"Authorization": f"Bearer {owner}"}, json={"input": []})
        assert r.headers["X-Brepper-Hermes-Profile"] == "default"
        assert ask(owner).status_code == 200 and seen[-1] == ("/v1/chat/completions", "Bearer owner-key")
        n = len(seen)
        assert ask(guest).status_code == 404 and len(seen) == n         # nothing reached any bot
        # A device nobody chose a bot for reaches none, least of all the owner's.
        assert ask(new).status_code == 404 and len(seen) == n
        modes = lambda t: c.get("/api/modes", headers={"Authorization": f"Bearer {t}"}).json()["bot"]  # noqa: E731
        assert modes(anna) is True and modes(owner) is True and modes(guest) is False and modes(new) is False
        # The file holds keys: only the user may read it.
        import os as _os
        import stat as _stat
        if _os.name == "posix":
            assert _stat.S_IMODE((tmp_path / "people.json").stat().st_mode) == 0o600
    finally:
        srv.shutdown()


def test_a_desktop_client_gets_the_words_as_spoken_from_a_workstation_with_written_text(polish_client, monkeypatch):
    """The centre of the circle ("Verbatim") on a PC whose speech recognition
    runs on the workstation: the workstation has written text on, but the
    desktop app makes written text itself, so it asks for the raw words."""
    c, token, _, _ = polish_client
    FakeRecognizer.delay = 0.0
    FakePolish.calls = []

    def post(url, files=None, data=None, headers=None, timeout=None):
        r = c.post("/v1/audio/transcriptions", files=files, data=data, headers=headers)
        r.raise_for_status = lambda: None
        return r
    monkeypatch.setattr(core.requests, "post", post)
    cfg = dict(core.DEFAULT_CONFIG, provider="dictate_server", server_url="http://ws:8000", server_token=token,
               vocabulary="")
    text = core.transcribe(np.zeros(16000, dtype=np.int16), cfg)
    assert text == "t4" and FakePolish.calls == []


def test_an_email_mode_saved_in_the_old_wording_gets_the_new_one():
    import pie
    from server.app import resolve_mode
    old = next(iter(pie.RETIRED_INSTRUCTIONS))
    cfg = {"polish_modes": [{"name": "Email", "instructions": old}]}
    new = resolve_mode(cfg, "Email")
    assert new == pie.DEFAULT_MODES[1]["instructions"] and "never a placeholder" in new
    assert pie.modes_for(cfg)[0]["instructions"] == new
