"""People post kodi.log publicly when something doesn't work. Whatever they typed (or pasted into the
wrong field), no password and no token may ever get into it."""
import os
import random
import re
import socket
import tempfile
import unittest
from unittest import mock

from _bench import new_python, run_plugin  # sets up the fake Kodi modules, keep it first
import requests
import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs
from fake_ha import FakeHA
from lib.homeassistant import hide_address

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

    def assertNothingLeaked(self, what, may_be_silent=False):
        log = "\n".join(str(message) for _, message in xbmc.LOG).lower()
        self.assertTrue(log or may_be_silent, "nothing was logged at all, so this proves nothing")
        self.assertNotIn(PASSWORD, log, "%r got into the log" % (what,))
        # not even a piece of the token (its first part is the same for everybody, so that one doesn't count)
        token = TOKEN.lower()
        for start in range(token.index(".") + 1, len(token) - 11):
            self.assertNotIn(token[start:start + 12], log, "a piece of the token got into the log: %r" % (what,))

    def service_looks(self, **settings):
        from plugin._service import WeatherService
        new_python()
        xbmc.reset()
        xbmcgui.reset()
        xbmcaddon.reset(**dict(settings, logEnabled="true"))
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


class TestLogin(NoSecretsTestCase):
    """user:password@host typed as the address. With a #, / or ? in the password it reads like another host
    (the user name) with the first digits of the password as its port."""
    def assertNotLogged(self, address, secrets):
        log = "\n".join(str(message) for _, message in xbmc.LOG)
        for secret in secrets:
            self.assertIsNone(re.search(r"(?<![0-9a-z])%s(?![0-9a-z])" % re.escape(secret), log, re.IGNORECASE),
                              "%r of %r got into the log:\n%s" % (secret, address, log))

    def everywhere(self, address, secrets, setup=True):
        run_plugin(ha_server=address, ha_key="x" * 40, logEnabled="true", ha_request_attempts="1")
        self.assertNotLogged(address, secrets)
        self.service_looks(ha_server=address, ha_key="x" * 40)
        self.assertNotLogged(address, secrets)
        if setup:
            run_plugin(argv=("setup", "fix"), ha_server=address, ha_key="x" * 40, logEnabled="true",
                       before_run=lambda: xbmcgui.ANSWERS.append(("input", "")))
            self.assertNotLogged(address, secrets)
            run_plugin(argv=("setup",), logEnabled="true",          # typed right there, then Back
                       before_run=lambda: xbmcgui.ANSWERS.extend([("input", address), ("input", "")]))
            self.assertNotLogged(address, secrets)

    def test_digits_first(self):
        for address, secrets in (
                ("http://john.doe:1234#@ha.local", ["1234", "john.doe"]),
                ("https://me@example.com:12/34@ha.example.com", ["12", "34", "example.com:12"]),
                ("http://john.doe:12#34@ha.local:8123/lovelace", ["12", "34", "john.doe"]),
                ("http://user:8123#x@ha.local", ["8123"]),
                ("zaphod:48213?x@ha.local", ["48213", "zaphod"]),
                ("http://zaphod:0815/x@ha.local", ["0815", "815", "zaphod"]),
                ("http://j\u00f3zef.k:4821#x@ha.local", ["4821", "j\u00f3zef.k", "xn--jzef-qqa.k"])):
            with self.subTest(address=address):
                self.everywhere(address, secrets)

    def test_random_logins(self):
        dice = random.Random(20261226)
        for _ in range(300):
            digits = str(dice.randrange(10, 65535))
            word = "".join(dice.choice("bcdfghjklmnpqrstvwxz") for _ in range(5))
            pieces = [digits, word] + [dice.choice("#/?:@%&=+[]\\ ~;,!.-_") for _ in range(dice.randrange(1, 5))]
            dice.shuffle(pieces)
            if dice.random() < 0.6:                 # the nasty ones start with the digits
                pieces.remove(digits)
                pieces.insert(0, digits)
            address = "%s%s:%s@%s" % (dice.choice(("http://", "https://", "")), dice.choice(("john.doe", "zaphod")),
                                      "".join(pieces), dice.choice(("ha.local", "ha.local:8123", "ha", "10.0.0.7/x")))
            with self.subTest(address=address):
                self.everywhere(address, [digits, word], setup=False)

    def test_somebody_answers_at_the_misread_address(self):
        """Then the add-on saves that address itself (with https), and what's logged later is still a secret."""
        for check_ssl in ("true", "false"):         # a certificate nobody can check, and Home Assistant itself
            for typed in ("http://me@127.0.0.1:%s/34@ha.example.com", "http://127.0.0.1:%s#x@ha.local"):
                with self.subTest(typed=typed, check_ssl=check_ssl):
                    with FakeHA(tls=True) as other:
                        port = other.url.rsplit(":", 1)[1]
                        settings = dict(ha_server=typed % port, ha_check_ssl=check_ssl, ha_key="x" * 40, logEnabled="true")
                        self.service_looks(**settings)
                        self.assertNotLogged(typed, [port])
                        saved = dict(xbmcaddon.SETTINGS)
                        self.assertTrue(saved["ha_server"].startswith("https://127.0.0.1:" + port), saved)
                        run_plugin(argv=("setup",), before_run=lambda: xbmcgui.ANSWERS.extend(
                            [("yesno", False)] if check_ssl == "true" else [("select", -1)]), **settings)
                        self.assertNotLogged(typed, [port])
                    for later in (saved, dict(saved, ha_check_ssl="true")):
                        run_plugin(**later)
                        self.assertNotLogged(typed, [port])
                        self.service_looks(**later)
                        self.assertNotLogged(typed, [port])

    def test_typed_in_the_setup_and_somebody_answers(self):
        with FakeHA() as other:
            port = other.url.rsplit(":", 1)[1]
            typed = "http://127.0.0.1:%s#x@ha.local" % port
            run_plugin(argv=("setup",), logEnabled="true",
                       before_run=lambda: xbmcgui.ANSWERS.extend([("input", typed), ("select", -1)]))
            self.assertNotLogged(typed, [port])
            saved = dict(xbmcaddon.SETTINGS)
        run_plugin(**dict(saved, ha_key="x" * 40))
        self.assertNotLogged(typed, [port])

    def test_corrected_while_an_update_is_still_running(self):
        """The mistake gets noticed and fixed in the settings, but the update began with the old address."""
        typed, password = "http://john.doe:1234#x@ha.local", "my-old-password"

        def meanwhile(method, url, *args, **kwargs):
            xbmcaddon.SETTINGS.update(ha_server="http://ha.local:8123", ha_key="y" * 40)
            raise requests.exceptions.ConnectionError("%s said no to %s" % (url, password))
        with mock.patch("lib.homeassistant._http._request", meanwhile):
            run_plugin(ha_server=typed, ha_key=password, logEnabled="true", ha_request_attempts="1")
        self.assertNotLogged(typed, ["1234", "john.doe", password])

    def test_other_spellings_of_the_same_name(self):
        for typed, logged in (("http://john.doe.:12#x@ha", "Failed to resolve 'john.doe'"),
                              ("http://\ufb01nn.doe:12#x@ha", "host='finn.doe', port=12"),
                              ("http://stra\u00dfe.k:12#x@ha", "host='xn--strae-oqa.k', port=12")):
            hidden = hide_address(logged, typed)
            for secret in ("doe", "12", "xn--", ".k"):
                self.assertNotIn(secret, hidden)

    def test_a_setup_that_crashes(self):
        with mock.patch("plugin._setup.diagnose", side_effect=RuntimeError("bad " + TOKEN)):
            run_plugin(argv=("setup",), ha_server="http://ha.local:8123", ha_key=TOKEN)
        self.assertNothingLeaked("the crash")
        self.assertIn("RuntimeError", "\n".join(str(message) for _, message in xbmc.LOG))

    def test_an_ordinary_address_stays_readable(self):
        run_plugin(ha_server="http://ha.local:8123/lovelace", ha_key="x" * 40, ha_request_attempts="1")
        self.assertIn("http://ha.local:8123", "\n".join(message for _, message in xbmc.LOG))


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
        """e.g. the address leads to a debugging page which shows the request's headers. The log gets only
        the beginning of such a page, so the cut can fall anywhere in the token."""
        for before in range(0, 520, 9):
            text = "x" * before + " Bearer " + TOKEN + " and more " * 60
            for answer in ((200, text, "text/plain"), (500, text, "text/plain"), (404, {"message": text}, "application/json"),
                           (200, [text], "application/json"), (200, {"headers": text}, "application/json")):
                with self.subTest(before=before, status=answer[0], kind=type(answer[1]).__name__):
                    self.ha.raw["/api"] = answer
                    run_plugin(ha_server=self.ha.url, ha_key=TOKEN, logEnabled="true", ha_request_attempts="1")
                    self.assertNothingLeaked("echoed token")
                    self.service_looks(ha_server=self.ha.url, ha_key=TOKEN)
                    self.assertNothingLeaked("echoed token, service")

    def test_token_in_the_wrong_field(self):
        for field in ("ha_weather_forecast_entity_id", "ha_sun_entity_id", "loc_title"):
            for text in (TOKEN, "Bearer " + TOKEN, "weather." + TOKEN):
                with self.subTest(field=field, text=text[:12]):
                    settings = {"ha_server": self.ha.url, "ha_key": self.ha.token, field: text}
                    run_plugin(logEnabled="true", ha_request_attempts="1", **settings)
                    self.assertNothingLeaked(field)
                    self.service_looks(**settings)
                    self.assertNothingLeaked(field + ", service", may_be_silent=True)   # it's all fine there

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
