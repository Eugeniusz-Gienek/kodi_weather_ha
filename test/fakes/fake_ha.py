"""A tiny fake Home Assistant REST API for tests. Serves only what the add-on uses."""
import base64
import copy
import hashlib
import json
import os
import secrets
import struct
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import SkipTest as unittest_skip
from urllib.parse import parse_qs, urlencode, urlparse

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


class _QuietServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        """Clients hanging up is what many tests are about, not worth a traceback. Printing it from this
        thread while Python is already exiting even crashed the whole (green) test run on Python 3.14."""
        if not isinstance(sys.exc_info()[1], OSError):      # includes connection and TLS errors
            super().handle_error(request, client_address)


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
        # --- auth side ---------------------------------------------------
        self.extra_tokens = set()       # long-lived tokens created through the websocket
        self.onboarded = True
        self.supports_pkce = True       # HA 2026.10+; older HA ignores code_challenge/code_verifier
        self.user_logs_in = True        # False: the user never finishes HA's login page
        self.auth_codes = {}            # code -> dict(client_id, redirect_uri, challenge)
        self.refresh_tokens = {}        # refresh token -> client_id
        self.access_tokens = {}         # short-lived access token -> refresh token
        self.created_tokens = []        # (client_name, lifespan) of long-lived tokens made via websocket
        self.revoked = []
        self.ws_ping_first = False      # send a ping before answering, like a real server may
        self.ws_padding = 0             # make websocket answers this much longer (tests 16/64 bit lengths)
        # every long-lived token HA knows: token -> {id, client_name, created_at, last_used_at}
        self.token_info = {self.token: {"id": "rt-main", "client_name": "My scripts",
                                        "created_at": "2025-01-01T10:00:00+00:00", "last_used_at": None}}
        self.config = {"location_name": "Home", "version": "2026.12.1", "latitude": 52.23, "longitude": 21.01,
                       "time_zone": "Europe/Warsaw", "unit_system": {"temperature": "°C"}}

    def add_kodi_login(self, client_name, created_at="2026-12-01T10:00:00+00:00"):
        """A login some Kodi made earlier; returns its token."""
        token = "eyJllat." + secrets.token_hex(24)
        self.extra_tokens.add(token)
        self.token_info[token] = {"id": "rt-" + secrets.token_hex(4), "client_name": client_name,
                                  "created_at": created_at, "last_used_at": None}
        return token

    def kodi_login_names(self):
        return sorted(i["client_name"] for t, i in self.token_info.items() if t != self.token)

    def valid_token(self, token):
        return (token == self.token and token in self.token_info) or token in self.extra_tokens \
            or token in self.access_tokens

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
                if path.startswith("/auth/"):
                    return self._auth(method, path)
                if path == "/api/websocket":
                    return self._websocket()
                auth = self.headers.get("Authorization") or ""
                if not auth.startswith("Bearer ") or not fake.valid_token(auth[len("Bearer "):]):
                    return self._reply(401, "401: Unauthorized", "text/plain")
                if method == "GET" and path == "/api/config":
                    return self._reply(200, fake.config)
                if method == "GET" and path == "/api/states":
                    return self._reply(200, [dict(state, entity_id=entity_id) for entity_id, state in fake.entities.items()
                                             if isinstance(state, dict)])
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

            # -- /auth/* : enough of HA's OAuth2 (IndieAuth) to log in from a "phone" ---------------
            def _form(self):
                length = int(self.headers.get("Content-Length") or 0)
                return {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode()).items()}

            def _auth(self, method, path):
                query = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
                if method == "GET" and path == "/auth/providers":
                    if not fake.onboarded:
                        return self._reply(400, {"message": "Onboarding not finished", "code": "onboarding_required"})
                    return self._reply(200, {"providers": [{"name": "Home Assistant Local", "id": None,
                                                            "type": "homeassistant"}], "preselect_remember_me": False})
                if method == "GET" and path == "/auth/authorize":
                    client_id, redirect_uri = query.get("client_id", ""), query.get("redirect_uri", "")
                    if urlparse(client_id).netloc != urlparse(redirect_uri).netloc or not client_id:
                        return self._reply(400, "Invalid redirect URI", "text/plain")
                    if not fake.user_logs_in:
                        return self._reply(200, "<html>HA login page, nobody types anything</html>", "text/html")
                    code = secrets.token_hex(16)
                    fake.auth_codes[code] = {"client_id": client_id, "redirect_uri": redirect_uri,
                                             "challenge": query.get("code_challenge") if fake.supports_pkce else None}
                    target = redirect_uri + ("&" if "?" in redirect_uri else "?") + urlencode(
                        {"code": code, "state": query.get("state", "")})
                    self.send_response(302)
                    self.send_header("Location", target)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return None
                if method == "POST" and path == "/auth/token":
                    form = self._form()
                    if form.get("grant_type") != "authorization_code":
                        return self._reply(400, {"error": "unsupported_grant_type"})
                    entry = fake.auth_codes.pop(form.get("code", ""), None)
                    if entry is None or entry["client_id"] != form.get("client_id"):
                        return self._reply(400, {"error": "invalid_request", "error_description": "Invalid code"})
                    verifier = form.get("code_verifier") if fake.supports_pkce else None
                    if entry["challenge"]:
                        if not verifier:
                            return self._reply(400, {"error": "invalid_request", "error_description": "Code verifier required"})
                        digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
                        if digest != entry["challenge"]:
                            return self._reply(400, {"error": "invalid_grant"})
                    elif verifier:
                        return self._reply(400, {"error": "invalid_request"})
                    refresh, access = secrets.token_hex(32), secrets.token_hex(32)
                    fake.refresh_tokens[refresh] = entry["client_id"]
                    fake.access_tokens[access] = refresh
                    return self._reply(200, {"access_token": access, "token_type": "Bearer", "refresh_token": refresh,
                                             "expires_in": 1800, "ha_auth_provider": "homeassistant"})
                if method == "POST" and path == "/auth/revoke":
                    token = self._form().get("token", "")
                    if fake.refresh_tokens.pop(token, None) is not None:
                        fake.revoked.append(token)
                        for access, refresh in list(fake.access_tokens.items()):
                            if refresh == token:
                                del fake.access_tokens[access]
                    return self._reply(200, b"", "text/plain")
                return self._reply(404, "404: Not Found", "text/plain")

            # -- /api/websocket : server side of RFC 6455, small messages only ----------------------
            def _ws_send(self, opcode, payload):
                header = bytes([0x80 | opcode])
                if len(payload) < 126:
                    header += bytes([len(payload)])
                elif len(payload) < 65536:
                    header += bytes([126]) + struct.pack(">H", len(payload))
                else:
                    header += bytes([127]) + struct.pack(">Q", len(payload))
                self.wfile.write(header + payload)
                self.wfile.flush()

            def _ws_send_json(self, message):
                if fake.ws_ping_first:
                    self._ws_send(0x9, b"hello?")
                if fake.ws_padding and message.get("type") == "result":
                    message = dict(message, padding="x" * fake.ws_padding)
                self._ws_send(0x1, json.dumps(message).encode())

            def _ws_recv_json(self):
                while True:
                    b0, b1 = self.rfile.read(2)
                    length = b1 & 0x7F
                    if length == 126:
                        length = struct.unpack(">H", self.rfile.read(2))[0]
                    elif length == 127:
                        length = struct.unpack(">Q", self.rfile.read(8))[0]
                    if not b1 & 0x80:
                        raise ValueError("client frames must be masked")
                    mask = self.rfile.read(4)
                    data = bytes(b ^ mask[i % 4] for i, b in enumerate(self.rfile.read(length)))
                    opcode = b0 & 0x0F
                    if opcode == 0x8:
                        return None
                    if opcode == 0xA:       # pong
                        continue
                    return json.loads(data.decode())

            def _websocket(self):
                key = self.headers.get("Sec-WebSocket-Key", "")
                accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
                self.send_response(101, "Switching Protocols")
                self.send_header("Upgrade", "websocket")
                self.send_header("Connection", "Upgrade")
                self.send_header("Sec-WebSocket-Accept", accept.decode())
                self.end_headers()
                self.wfile.flush()
                self.close_connection = True
                self._ws_send_json({"type": "auth_required", "ha_version": fake.config["version"]})
                hello = self._ws_recv_json()
                if not hello or hello.get("type") != "auth" or not fake.valid_token(hello.get("access_token")):
                    self._ws_send_json({"type": "auth_invalid", "message": "Invalid access token or password"})
                    return
                self._ws_send_json({"type": "auth_ok", "ha_version": fake.config["version"]})
                connection_token = hello.get("access_token")
                while True:
                    msg = self._ws_recv_json()
                    if msg is None:
                        return
                    if msg.get("type") == "auth/long_lived_access_token":
                        name = msg.get("client_name")
                        if not name or not isinstance(msg.get("lifespan"), int):
                            self._ws_send_json({"id": msg.get("id"), "type": "result", "success": False,
                                                "error": {"code": "invalid_format", "message": "bad request"}})
                        elif any(name == n for n, _ in fake.created_tokens):
                            self._ws_send_json({"id": msg.get("id"), "type": "result", "success": False,
                                                "error": {"code": "unknown_error",
                                                          "message": "Client name %s already exists" % name}})
                        else:
                            token = fake.add_kodi_login(name, created_at="2026-12-07T10:00:00+00:00")
                            fake.created_tokens.append((name, msg["lifespan"]))
                            self._ws_send_json({"id": msg.get("id"), "type": "result", "success": True,
                                                "result": token})
                    elif msg.get("type") == "auth/refresh_tokens":
                        listed = [dict(info, type="long_lived_access_token", is_current=(token == connection_token),
                                       client_id=None, client_icon=None, expire_at=None, last_used_ip=None,
                                       auth_provider_type="homeassistant")
                                  for token, info in fake.token_info.items()]
                        listed.append({"id": "rt-browser", "client_name": None, "type": "normal",
                                       "client_id": "http://192.168.0.67:8123/", "is_current": False,
                                       "created_at": "2026-11-01T10:00:00+00:00", "last_used_at": None})
                        self._ws_send_json({"id": msg.get("id"), "type": "result", "success": True, "result": listed})
                    elif msg.get("type") == "auth/delete_refresh_token":
                        found = [t for t, i in fake.token_info.items() if i["id"] == msg.get("refresh_token_id")]
                        if not found:
                            self._ws_send_json({"id": msg.get("id"), "type": "result", "success": False,
                                                "error": {"code": "invalid_token_id", "message": "Received invalid token"}})
                        else:
                            fake.token_info.pop(found[0])
                            fake.extra_tokens.discard(found[0])
                            self._ws_send_json({"id": msg.get("id"), "type": "result", "success": True, "result": {}})
                    else:
                        self._ws_send_json({"id": msg.get("id"), "type": "result", "success": False,
                                            "error": {"code": "unknown_command", "message": "Unknown command."}})

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

        self._server = _QuietServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        if self.tls:
            context, self.cert_path = self._self_signed_context()
            self._server.socket = context.wrap_socket(self._server.socket, server_side=True)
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
                        "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-keyout", key, "-out", cert],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        return context, cert

    def stop(self):
        if self._server:
            self._server.shutdown()
            self._server.server_close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
