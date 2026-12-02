"""polish.ExternalServer against a stand-in that, like vLLM or NInfer,
refuses a request without a model name."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import polish


class Strict(BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *a):
        pass

    def _send(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send(200, {"data": [{"id": "qwen3.8-27b"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Strict.seen.append(body.get("model"))
        if not body.get("model"):
            self._send(400, {"error": {"message": "missing required field: model"}})
            return
        self._send(200, {"choices": [{"message": {"content": "Sauber."}}]})


@pytest.fixture
def strict():
    Strict.seen = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Strict)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/v1"
    srv.shutdown()


def test_without_a_model_name_the_servers_own_model_is_used(strict):
    s = polish.ExternalServer(strict, "", "")
    assert s.chat([{"role": "user", "content": "x"}], 10, 5) == "Sauber."
    assert s.chat([{"role": "user", "content": "y"}], 10, 5) == "Sauber."
    assert Strict.seen == ["qwen3.8-27b", "qwen3.8-27b"]          # asked once, then remembered
    assert polish.ExternalServer(strict, "other", "").chat([{"role": "user", "content": "z"}], 10, 5) == "Sauber."
    assert Strict.seen[-1] == "other"                              # a configured name wins


def test_the_connection_test_sends_a_real_request(strict, monkeypatch):
    ok, msg = polish.test_external(strict)
    assert ok and Strict.seen == ["qwen3.8-27b"]
    # A server whose listing works but whose answers fail is reported.
    monkeypatch.setattr(polish.ExternalServer, "_model", lambda self, timeout: "")
    ok, msg = polish.test_external(strict)
    assert not ok and "missing required field: model" in msg


def test_a_mac_gets_the_llama_cpp_build_for_its_graphics_chip(monkeypatch):
    import polish
    monkeypatch.setattr(polish.sys, "platform", "darwin")
    monkeypatch.setattr(polish.core, "IS_WINDOWS", False)
    monkeypatch.setattr(polish.core, "IS_LINUX", False)
    assert polish.supported()
    assert polish.resolve_device("auto") == "metal" and polish.resolve_device("cpu") == "cpu"
    assert [d for d, _ in polish.devices()] == ["auto", "cpu"]
    assert polish._ASSETS[("darwin", "metal")][0].startswith(f"llama-{polish.LLAMA_BUILD}-bin-macos-")
    assert polish.server_command(polish.Path("s"), polish.Path("m"), 1, "auto", 4)[polish.server_command(
        polish.Path("s"), polish.Path("m"), 1, "auto", 4).index("-ngl") + 1] == "all"
