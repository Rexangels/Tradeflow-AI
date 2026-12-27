"""Isolated WSGI restart test with a loopback-only calendar provider. No broker calls."""
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import threading


class Feed(BaseHTTPRequestHandler):
    def do_GET(self):
        release = datetime.now(timezone.utc) + timedelta(hours=2)
        data = [dict(title="Local test", country="USD", date=release.isoformat(), impact="High")]
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())


def run_app():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
    from tradeflow_api.wsgi import application
    from django.conf import settings
    if not settings.ECON_CALENDAR_URL.startswith("http://127.0.0.1:"):
        raise RuntimeError("Loopback only")
    # Use the full WSGI application without opening a public listener.
    from wsgiref.util import setup_testing_defaults
    env = {}
    setup_testing_defaults(env)
    env.update(PATH_INFO="/api/v1/market/economic-calendar", HTTP_HOST="localhost",
               QUERY_STRING="symbol=EURUSD", REQUEST_METHOD="GET")
    response = application(env, lambda status, headers: None)
    try:
        payload = json.loads(b"".join(response))
    finally:
        response.close()
    state = payload["calendar"]["source"]
    blocked = payload["shield_status"]["is_blocked"]
    print("WSGI", os.getpid(), state, "blocked", blocked, flush=True)
    expected = sys.argv[2]
    if state != expected or blocked != (expected != "live_ff_mirror"):
        raise RuntimeError("Unexpected calendar clearance")
    if expected == "unavailable" and payload["events"]:
        raise RuntimeError("Unexpected events during outage")


def verify():
    with tempfile.TemporaryDirectory() as work:
        server = HTTPServer(("127.0.0.1", 0), Feed)
        address = server.server_address
        env = dict(os.environ, DATABASE_URL="", SQLITE_DB_PATH=str(Path(work) / "test.sqlite3"),
                   TRADEFLOW_RESUME_FILTERED="0", DJANGO_SECRET_KEY="temporary",
                   DJANGO_ALLOWED_HOSTS="localhost", NO_PROXY="127.0.0.1", no_proxy="127.0.0.1",
                   ECON_CALENDAR_CACHE_PATH=str(Path(work) / "cache.json"),
                   ECON_CALENDAR_URL=f"http://127.0.0.1:{address[1]}/calendar")

        def restart(expected):
            subprocess.run([sys.executable, __file__, "app", expected], env=env, check=True, timeout=60)

        def online(listener):
            with listener:
                thread = threading.Thread(target=listener.serve_forever, daemon=True)
                thread.start()
                try:
                    restart("live_ff_mirror")
                finally:
                    listener.shutdown()
                    thread.join()

        online(server)
        restart("live_ff_mirror_stale")
        env["ECON_CALENDAR_CACHE_PATH"] = str(Path(work) / "cold.json")
        restart("unavailable")
        online(HTTPServer(address, Feed))


if __name__ == "__main__":
    if sys.argv[1:] and sys.argv[1] == "app":
        run_app()
    else:
        verify()
