"""Local web server for the window. Listens on 127.0.0.1 only."""
from __future__ import annotations

import json
import queue
import secrets
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .config import UI_DIR
from .hub import sse_message

STATIC = {
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/favicon.ico": ("icon.ico", "image/x-icon"),  # window title bar and taskbar icon (tools/make_icon.py)
}


def make_server(app, port: int) -> ThreadingHTTPServer:
    token = secrets.token_urlsafe(24)  # only the page we serve knows it

    class Handler(BaseHTTPRequestHandler):
        server_version = "MeetingAssistant"

        def log_message(self, fmt, *args):  # keep the console quiet
            pass

        # ---- helpers ----------------------------------------------------------------
        def _host_ok(self) -> bool:
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            return host in ("127.0.0.1", "localhost")

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, data: dict) -> None:
            self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        # ---- GET --------------------------------------------------------------------
        def do_GET(self):
            if not self._host_ok():
                return self._send(403, b"Forbidden", "text/plain")
            url = urlsplit(self.path)
            if url.path in ("/", "/index.html"):
                html = (UI_DIR / "index.html").read_text(encoding="utf-8").replace("__TOKEN__", token)
                return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            if url.path in STATIC:
                name, ctype = STATIC[url.path]
                return self._send(200, (UI_DIR / name).read_bytes(), ctype)
            if url.path == "/events":
                if parse_qs(url.query).get("token", [""])[0] != token:
                    return self._send(403, b"Forbidden", "text/plain")
                return self._events()
            return self._send(404, b"Not found", "text/plain")

        def _events(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            q = app.hub.subscribe()
            try:
                self.wfile.write(sse_message("snapshot", app.snapshot()))
                self.wfile.flush()
                while not app.quitting:
                    try:
                        message = q.get(timeout=15)
                    except queue.Empty:
                        message = b": keep-alive\n\n"
                    self.wfile.write(message)
                    self.wfile.flush()
            except OSError:
                pass  # window closed or reloaded
            finally:
                app.hub.unsubscribe(q)

        # ---- POST /api/<action> -----------------------------------------------------
        def do_POST(self):
            if not self._host_ok() or self.headers.get("X-Token") != token:
                return self._send(403, b"Forbidden", "text/plain")
            try:
                length = min(int(self.headers.get("Content-Length") or 0), 1_000_000)
                body = json.loads(self.rfile.read(length) or b"{}") if length else {}
                if not isinstance(body, dict):
                    raise ValueError("body must be a JSON object")
            except (ValueError, json.JSONDecodeError) as exc:
                return self._json(400, {"ok": False, "error": f"Bad request: {exc}"})
            action = urlsplit(self.path).path.removeprefix("/api/")
            handlers = {
                "start": lambda: app.start_listening(),
                "stop": lambda: app.stop_listening(),
                "mic": lambda: app.set_mic(body.get("on", True)),
                "auto": lambda: app.set_auto(body.get("on", True)),
                "screen": lambda: app.set_watch_screen(body.get("on", True)),
                "topmost": lambda: app.set_topmost(body.get("on", True)),
                "suggest": lambda: (app.copilot.suggest_now(), {"ok": True})[1],
                "ask": lambda: app.ask(str(body.get("question", ""))),
                "summary": lambda: app.summarize(),
                "settings": lambda: app.update_settings(body),
                "devices": lambda: app.devices(),
                "knowledge": lambda: app.knowledge_info(bool(body.get("reload"))),
                "pick": lambda: app.pick_knowledge(str(body.get("kind", "files"))),
                "check_source": lambda: app.check_source(str(body.get("source", ""))),
                "keys": lambda: app.set_api_keys(body),
                "test_key": lambda: app.test_key(),
                "profile_save": lambda: app.profile_save(str(body.get("name", ""))),
                "profile_load": lambda: app.profile_load(str(body.get("name", ""))),
                "profile_delete": lambda: app.profile_delete(str(body.get("name", ""))),
                "share": lambda: app.share_copy(bool(body.get("include_knowledge"))),
                "open": lambda: app.open_target(str(body.get("target", "folder"))),
                "new_meeting": lambda: app.new_meeting(),
                "quit": lambda: _quit(),
            }
            handler = handlers.get(action)
            if handler is None:
                return self._json(404, {"ok": False, "error": f"Unknown action: {action}"})
            try:
                result = handler()
            except Exception as exc:
                traceback.print_exc()
                result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            return self._json(200, result)

    server = None
    for candidate in range(port, port + 20):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", candidate), Handler)
            break
        except OSError:
            continue
    if server is None:
        raise RuntimeError(f"No free port between {port} and {port + 19}.")
    server.daemon_threads = True

    def _quit() -> dict:
        def later():
            app.shutdown()
            server.shutdown()
        threading.Thread(target=later, daemon=True).start()
        return {"ok": True}

    return server
