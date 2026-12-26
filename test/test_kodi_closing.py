"""Kodi can't close while one of the add-on's scripts is still running, and a script can't end while it
waits for an answer. So when Kodi closes, everything that waits has to let go at once - here with a
"Home Assistant" which takes every request and then never says a word."""
import os
import socket
import ssl
import threading
import time
import unittest
from unittest import mock

from _bench import run_plugin  # sets up the fake Kodi modules, keep it first
import requests
import xbmc
import xbmcaddon
import xbmcgui
from fake_ha import FakeHA
from lib.homeassistant import PhoneLogin, _closing, _http
from plugin._closing import hang_up_when_kodi_closes

KODI_CLOSES_AFTER = 0.7
PATIENCE = 2.5          # way below the timeouts of the requests (up to 20 s)


class SilentServer:
    def __init__(self, tls_context=None):
        self._listener = socket.create_server(("127.0.0.1", 0))
        self._context = tls_context
        self._taken = []
        self.asked = threading.Event()
        self.url = "%s://127.0.0.1:%d" % ("https" if tls_context else "http", self._listener.getsockname()[1])
        threading.Thread(target=self._accept, name="test server", daemon=True).start()

    def _accept(self):
        while True:
            try:
                taken, _ = self._listener.accept()
                if self._context:
                    taken = self._context.wrap_socket(taken, server_side=True)
                self._taken.append(taken)
                self.asked.set()
            except ssl.SSLError:
                continue
            except OSError:
                return

    def stop(self):
        self._listener.close()
        for taken in self._taken:
            taken.close()


class ClosingTestCase(unittest.TestCase):
    def setUp(self):
        self.addCleanup(_closing.start_over)        # Kodi would start a new Python for the next script
        for patcher in (mock.patch("lib.homeassistant._discovery.query_mdns", return_value=[]),
                        mock.patch.dict("os.environ", {"NO_PROXY": "*", "no_proxy": "*"})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def silent(self, tls=False):
        context = None
        if tls:
            with FakeHA(tls=True) as ha:
                context, _ = ha._self_signed_context()
        server = SilentServer(context)
        self.addCleanup(server.stop)
        return server

    def kodi_closes_soon(self):
        def close():
            xbmc.STATE["abort_after"] = 0
        timer = threading.Timer(KODI_CLOSES_AFTER, close)
        timer.start()
        self.addCleanup(timer.cancel)

    def assertLetsGo(self, action):
        before = set(threading.enumerate())
        started = time.monotonic()
        action()
        for thread in set(threading.enumerate()) - before:
            if not thread.name.startswith("test "):     # Kodi waits for every thread a script leaves behind
                thread.join(PATIENCE * 2)
        took = time.monotonic() - started
        self.assertGreater(took, KODI_CLOSES_AFTER * 0.8, "it didn't even wait for the answer, so this proves nothing")
        self.assertLess(took, PATIENCE, "Kodi would have to wait for this")


class TestLettingGo(ClosingTestCase):
    def service_check(self, server):
        from plugin._service import WeatherService
        xbmc.reset()
        xbmcgui.reset()
        xbmcaddon.reset(ha_server=server.url, ha_key="x" * 40, ha_check_ssl="false",
                        ha_uuid="u-dom " + server.url)
        xbmc.CORE_SETTINGS["weather.addon"] = "weather.ha"
        service = WeatherService(ask=lambda *a, **k: False)
        service.next_check = 0
        self.kodi_closes_soon()
        self.assertLetsGo(service.tick)
        self.assertIsNone(service.last_finding, "a closing Kodi says nothing about Home Assistant")
        self.assertEqual(xbmcgui.NOTIFICATIONS, [])

    def test_service(self):
        self.service_check(self.silent())

    def test_service_https(self):
        self.service_check(self.silent(tls=True))

    def test_weather_update(self):
        server = self.silent()
        self.assertLetsGo(lambda: run_plugin(ha_server=server.url, ha_key="x" * 40, ha_request_attempts="3",
                                             before_run=self.kodi_closes_soon))

    def test_setup(self):
        server = self.silent()
        self.assertLetsGo(lambda: run_plugin(argv=("setup", "fix"), ha_server=server.url, ha_key="x" * 40,
                                             before_run=self.kodi_closes_soon))


class TestNothingNew(ClosingTestCase):
    def test_nothing_of_kodi_is_kept(self):
        """Kodi logs a warning about every object of its own which a script still holds at its end."""
        with hang_up_when_kodi_closes():
            self.assertIsNotNone(_closing._ask_kodi)
        self.assertIsNone(_closing._ask_kodi)

    def test_no_repair_when_kodi_closes_between_two_tries(self):
        """Home Assistant is switched off, the update waits for its next try, and Kodi closes. A new
        connection now could take 5 s to fail."""
        asked = []

        def switched_off(method, url, *args, **kwargs):
            asked.append(url)
            xbmc.STATE["abort_after"] = 0
            raise requests.exceptions.ConnectionError("switched off")
        with mock.patch("lib.homeassistant._http._request", switched_off):
            run_plugin(ha_server="http://127.0.0.1:1", ha_key="x" * 40, ha_request_attempts="5")
        self.assertEqual(len(asked), 1)


class TestLastForecast(ClosingTestCase):
    def test_half_a_forecast_is_not_kept(self):
        """The last good forecast is what's shown when Home Assistant is off later. Kodi closing in the
        middle of an update must not replace it with one without hours and days."""
        with FakeHA() as ha:
            run_plugin(ha_server=ha.url, ha_key=ha.token)
            path = os.path.join(xbmcaddon.INFO["profile"], "last_forecast.json")
            with open(path, encoding="utf-8") as f:
                good = f.read()
            self.assertIn("Hourly.1.Temperature", good)
            real = _http._request

            def kodi_closes(method, *args, **kwargs):
                if method == "POST":
                    xbmc.STATE["abort_after"] = 0
                return real(method, *args, **kwargs)
            with mock.patch("lib.homeassistant._http._request", kodi_closes):
                result = run_plugin(keep_profile=True, ha_server=ha.url, ha_key=ha.token)
            with open(path, encoding="utf-8") as f:
                self.assertEqual(f.read(), good)
            self.assertEqual(result.notifications, [])
            self.assertEqual([m for level, m in xbmc.LOG if level >= xbmc.LOGWARNING], [])


class TestPhoneLogin(ClosingTestCase):
    def test_home_assistant_goes_silent_during_the_login(self):
        xbmc.reset()
        ha = FakeHA().start()
        self.addCleanup(ha.stop)
        server = self.silent()
        login = PhoneLogin(ha.url, "127.0.0.1", "Kodi weather", True)
        phone_url = login.start()

        def phone():
            page = requests.get(phone_url, timeout=30, allow_redirects=False)       # -> HA's login page
            back = requests.get(page.headers["Location"], timeout=30, allow_redirects=False)
            login.ha_url = server.url                                               # HA hangs from here on
            try:
                requests.get(back.headers["Location"], timeout=30)
            except requests.exceptions.RequestException:
                pass

        def script():
            with hang_up_when_kodi_closes():
                threading.Thread(target=phone, name="test phone", daemon=True).start()
                self.assertTrue(server.asked.wait(5))
                self.kodi_closes_soon()
                login.wait(should_stop=xbmc.Monitor().abortRequested, timeout=30)
                login.close()
        self.assertLetsGo(script)

    def test_a_phone_which_connects_and_says_nothing(self):
        """Browsers open spare connections in advance. One of those mustn't hold up the end of the setup."""
        login = PhoneLogin("http://127.0.0.1:1", "127.0.0.1", "Kodi weather", True)
        xbmc.reset()
        before = set(threading.enumerate())
        phone_url = login.start()
        port = int(phone_url.rsplit(":", 1)[1].split("/")[0])
        with socket.create_connection(("127.0.0.1", port)):
            time.sleep(0.3)
            login.close()
            started = time.monotonic()
            for thread in set(threading.enumerate()) - before:
                thread.join(8)
                self.assertFalse(thread.is_alive(), "Kodi would wait for %s" % thread.name)
            self.assertLess(time.monotonic() - started, 7)


class TestWebSocket(ClosingTestCase):
    def test_silent(self):
        from lib.homeassistant._websocket import MiniWebSocket, WebSocketError
        xbmc.reset()
        server = self.silent()

        def script():
            with hang_up_when_kodi_closes():
                self.kodi_closes_soon()
                with self.assertRaises(WebSocketError):
                    MiniWebSocket(server.url.replace("http", "ws") + "/api/websocket")
        self.assertLetsGo(script)


class TestAfterwards(ClosingTestCase):
    def test_everything_works_as_usual_when_kodi_stays_open(self):
        before = set(threading.enumerate())
        with FakeHA() as ha:
            for _ in range(2):
                result = run_plugin(ha_server=ha.url, ha_key=ha.token)
                self.assertIsNone(result.error, result.error)
                self.assertEqual(result.props["Weather.IsFetched"], "true")
        for thread in set(threading.enumerate()) - before:
            self.assertFalse(thread.name.startswith("weather.ha"), "left behind: %s" % thread.name)


if __name__ == "__main__":
    unittest.main()
