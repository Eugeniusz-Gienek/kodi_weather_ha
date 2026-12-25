"""People post kodi.log publicly when something doesn't work. Whatever they typed (or pasted into the
wrong field), no password and no token may ever get into it."""
import os
import socket
import tempfile
import unittest
from unittest import mock

from _bench import run_plugin  # sets up the fake Kodi modules, keep it first
import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs
from fake_ha import FakeHA

PASSWORD = "hunter2secret"
# the shape of a real long-lived token: three parts, the middle one longer than any host name part can be
TOKEN = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9." + "eyJpc3MiOiJ" + "c2VjcmV0" * 12 + ".S1gnatureS1gnatureS1gnatureS1gnatureS1gnat"

ADDRESSES = [
    "http://user:%s@ha.local:8123" % PASSWORD,
    "http://user:pa#%s@ha.local:8123" % PASSWORD,
    "http://user:pa/%s@ha.local:8123" % PASSWORD,
    "http://user:pa?%s@ha.local:8123" % PASSWORD,
    "http://user:%s@ha.local:81x" % PASSWORD,
    "http://user:%s#1@ha.local" % PASSWORD,
    "http://%s:12#34@ha.local" % PASSWORD,
    "user:%s@ha.local:8123" % PASSWORD,
    "Authorization: Bearer " + TOKEN,
    "Bearer " + TOKEN,
    TOKEN,
    "http://" + TOKEN,
    "http://ha.local:8123 " + TOKEN,
    "http://ha.local:" + TOKEN,
]
TOKENS = [TOKEN, "Bearer " + TOKEN, TOKEN + "\u017c", "\u201e" + TOKEN + "\u201d", TOKEN + "\r\nX-Other: 1"]


class NoSecretsTestCase(unittest.TestCase):
    def setUp(self):
        real = socket.getaddrinfo

        def only_this_machine(host, *args, **kwargs):       # no waiting for names which don't exist
            if host in ("127.0.0.1", "localhost"):
                return real(host, *args, **kwargs)
            raise socket.gaierror(-2, "Name or service not known")
        for patcher in (mock.patch("lib.homeassistant._discovery.query_mdns", return_value=[]),
                        mock.patch("socket.getaddrinfo", only_this_machine),
                        mock.patch.dict(os.environ, {"NO_PROXY": "*", "no_proxy": "*"})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def assertNothingLeaked(self, what):
        log = "\n".join(str(message) for _, message in xbmc.LOG).lower()
        self.assertTrue(log, "nothing was logged at all, so this proves nothing")
        for secret in (PASSWORD, TOKEN[40:60], TOKEN[-20:]):
            self.assertNotIn(secret.lower(), log, "%r got into the log" % (what,))

    def service_looks(self, **settings):
        from plugin._service import WeatherService
        xbmc.reset()
        xbmcgui.reset()
        xbmcaddon.reset(logEnabled="true", **settings)
        xbmc.CORE_SETTINGS["weather.addon"] = "weather.ha"
        service = WeatherService(clock=lambda: 1000000.0, ask=lambda *a, **k: False)
        for _ in range(2):
            service.check(1000000.0)


class TestAddress(NoSecretsTestCase):
    def test_weather_update(self):
        for address in ADDRESSES:
            with self.subTest(address=address):
                run_plugin(ha_server=address, ha_key="x", logEnabled="true", ha_request_attempts="1")
                self.assertNothingLeaked(address)

    def test_service(self):
        for address in ADDRESSES:
            with self.subTest(address=address):
                self.service_looks(ha_server=address, ha_key="x")
                self.assertNothingLeaked(address)

    def test_setup(self):
        for address in ADDRESSES:
            with self.subTest(address=address):
                run_plugin(argv=("setup", "fix"), ha_server=address, ha_key="x", logEnabled="true",
                           before_run=lambda: xbmcgui.ANSWERS.append(("input", "")))
                self.assertNothingLeaked(address)


class TestToken(NoSecretsTestCase):
    def setUp(self):
        super().setUp()
        self.ha = FakeHA().start()
        self.addCleanup(self.ha.stop)

    def test_strange_tokens(self):
        for token in TOKENS:
            with self.subTest(token=token):
                run_plugin(ha_server=self.ha.url, ha_key=token, logEnabled="true", ha_request_attempts="1")
                self.assertNothingLeaked(token)
                self.service_looks(ha_server=self.ha.url, ha_key=token)
                self.assertNothingLeaked(token)

    def test_server_that_echoes_what_it_got(self):
        """e.g. the address leads to a debugging page which shows the request's headers"""
        self.ha.raw["/api"] = (200, "GET /\nAuthorization: Bearer " + TOKEN, "text/plain")
        run_plugin(ha_server=self.ha.url, ha_key=TOKEN, logEnabled="true", ha_request_attempts="1")
        self.assertNothingLeaked("echoed token")

    def test_token_file_in_another_encoding(self):
        """Windows Notepad's "Unicode" is UTF-16, which can't be read as UTF-8"""
        folder = tempfile.mkdtemp()
        path = os.path.join(folder, "token.txt")
        with open(path, "wb") as f:
            f.write(b"\xff\xfe" + TOKEN.encode("ascii"))
        strict = mock.patch.object(xbmcvfs.File, "read", lambda f, size=-1: f._f.read().decode("utf-8"))
        with strict:
            run_plugin(argv=("setup", "fix"), ha_server=self.ha.url, ha_key="", logEnabled="true",
                       before_run=lambda: xbmcgui.ANSWERS.extend([("select", 2), ("browseSingle", path)]))
        self.assertTrue([m for _, m in xbmc.LOG if "unreadable" in m], "the test didn't get to the file")
        self.assertNothingLeaked("token file")


if __name__ == "__main__":
    unittest.main()
