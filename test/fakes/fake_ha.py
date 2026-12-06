"""A tiny fake Home Assistant REST API for tests. Serves only what the add-on uses."""
import copy
import json
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import SkipTest as unittest_skip
from urllib.parse import urlparse

TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJpc3MiOiJmYWtlIn0.c2lnbmF0dXJl"


def _iso(dt):
    return dt.isoformat()


def weather_state(state="cloudy"):
    return {
        "entity_id": "weather.forecast_home",
        "state": state,
        "attributes": {
            "temperature": 3.4, "dew_point": 0.9, "temperature_unit": "°C",
            "humidity": 83, "cloud_coverage": 90, "uv_index": 0.4,
            "pressure": 1012.3, "pressure_unit": "hPa",
            "wind_bearing": 225.0, "wind_speed": 14.4, "wind_speed_unit": "km/h",
            "visibility_unit": "km", "precipitation_unit": "mm",
            "attribution": "Weather forecast from met.no", "friendly_name": "Forecast Home",
            "supported_features": 3,
        },
    }


def sun_state(state="below_horizon"):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    return {
        "entity_id": "sun.sun",
        "state": state,
        "attributes": {
            "next_dawn": _iso(now + timedelta(hours=10)), "next_dusk": _iso(now + timedelta(hours=1)),
            "next_midnight": _iso(now + timedelta(hours=6)), "next_noon": _iso(now + timedelta(hours=18)),
            "next_rising": _iso(now + timedelta(hours=11)), "next_setting": _iso(now + timedelta(hours=2)),
            "elevation": -3.2, "azimuth": 231.5, "rising": False, "friendly_name": "Sun",
        },
    }


def hourly(n=24):
    start = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    return [{
        "condition": "rainy" if i % 3 else "cloudy", "datetime": _iso(start + timedelta(hours=i)),
        "wind_bearing": 200.0 + i, "cloud_coverage": 80, "temperature": 3.0 + i / 10,
        "uv_index": 0.0, "wind_speed": 12.0, "precipitation": 0.4, "humidity": 85,
    } for i in range(n)]


def daily(n=7):
    start = datetime.now(timezone.utc).replace(hour=11, minute=0, second=0, microsecond=0)
    return [{
        "condition": "partlycloudy", "datetime": _iso(start + timedelta(days=i)),
        "wind_bearing": 180.0, "uv_index": 1.0, "temperature": 5.0 + i, "templow": -1.0 + i,
        "wind_speed": 10.0, "precipitation": 1.2, "humidity": 80,
    } for i in range(n)]


class FakeHA:
    """Configure .entities / .forecasts / .raw, start(), use .url, stop()."""

    def __init__(self, tls=False):
        self.tls = tls      # serve https with a freshly made self-signed certificate
        self.token = TOKEN
        self.entities = {"weather.forecast_home": weather_state(), "sun.sun": sun_state()}
        self.forecasts = {"hourly": hourly(), "daily": daily()}
        # path prefix -> (status, body, content_type); overrides normal handling
        self.raw = {}
        self.hits = []
        self._server = None

    # -- server plumbing -------------------------------------------------
    def start(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _reply(self, status, body, ctype="application/json"):
                data = body if isinstance(body, bytes) else (
                    body.encode() if isinstance(body, str) else json.dumps(body).encode())
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _handle(self, method):
                path = urlparse(self.path).path
                fake.hits.append((method, path))
                for prefix, (status, body, ctype) in fake.raw.items():
                    if path.startswith(prefix):
                        return self._reply(status, body, ctype)
                if self.headers.get("Authorization") != "Bearer " + fake.token:
                    return self._reply(401, "401: Unauthorized", "text/plain")
                if method == "GET" and path == "/api/":
                    return self._reply(200, {"message": "API running."})
                if method == "GET" and path.startswith("/api/states/"):
                    entity_id = path[len("/api/states/"):]
                    if entity_id not in fake.entities:
                        return self._reply(404, {"message": "Entity not found."})
                    return self._reply(200, fake.entities[entity_id])
                if method == "POST" and path == "/api/services/weather/get_forecasts":
                    length = int(self.headers.get("Content-Length") or 0)
                    req = json.loads(self.rfile.read(length) or b"{}")
                    entity_id, kind = req.get("entity_id"), req.get("type")
                    return self._reply(200, {"changed_states": [], "service_response": {
                        entity_id: {"forecast": copy.deepcopy(fake.forecasts.get(kind, []))}}})
                return self._reply(404, "404: Not Found", "text/plain")

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

        self._server = HTTPServer(("127.0.0.1", 0), Handler)
        if self.tls:
            self._server.socket = self._self_signed_context().wrap_socket(self._server.socket, server_side=True)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    @property
    def url(self):
        return "%s://127.0.0.1:%d" % ("https" if self.tls else "http", self._server.server_port)

    @staticmethod
    def _self_signed_context():
        if not shutil.which("openssl"):
            raise unittest_skip("openssl not available")
        folder = tempfile.mkdtemp(prefix="fake-ha-tls-")
        key, cert = os.path.join(folder, "key.pem"), os.path.join(folder, "cert.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=127.0.0.1", "-keyout", key, "-out", cert],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        return context

    def stop(self):
        if self._server:
            self._server.shutdown()
            self._server.server_close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
