"""End-to-end scenarios: the whole add-on against a fake Home Assistant.

The one rule every scenario checks: nothing may escape to Kodi (that is what shows users the
"script error" dialog and the PythonToCppException in the log).
"""
import unittest

from _bench import run_plugin  # sets up the fake Kodi modules, keep it first
import xbmc
from fake_ha import FakeHA


class ScenarioTestCase(unittest.TestCase):
    def setUp(self):
        self.ha = FakeHA().start()

    def tearDown(self):
        self.ha.stop()

    def run_ok(self, **settings):
        base = {"ha_server": self.ha.url, "ha_key": self.ha.token}
        base.update(settings)
        result = run_plugin(**base)
        self.assertIsNone(result.error, "exception escaped to Kodi:\n%s" % result.error)
        return result


class TestHappyPath(ScenarioTestCase):
    def test_normal_forecast(self):
        r = self.run_ok()
        self.assertEqual(r.props["Current.Temperature"], "3 °C")
        self.assertEqual(r.props["Weather.IsFetched"], "true")
        self.assertTrue(r.props["Hourly.1.Temperature"])
        self.assertTrue(r.props["Daily.1.HighTemperature"])
        self.assertEqual(r.notifications, [])


class TestConnectionProblems(ScenarioTestCase):
    def test_unreachable(self):
        r = self.run_ok(ha_server="http://127.0.0.1:1", ha_request_attempts="3")
        self.assertEqual(r.notifications, ["addon#30021"])
        self.assertEqual(len(xbmc.WAITS), 2)          # waited between the 3 attempts
        self.assertEqual(r.props.get("Weather.IsFetched", ""), "")

    def test_address_without_http(self):
        self.run_ok(ha_server=self.ha.url.replace("http://", ""))
        self.assertIn(("GET", "/api/states/weather.forecast_home"), self.ha.hits)

    def test_address_copied_from_browser(self):
        r = self.run_ok(ha_server=self.ha.url + "/lovelace/0?edit=1")
        self.assertEqual(r.props["Weather.IsFetched"], "true")

    def test_unusable_address(self):
        r = self.run_ok(ha_server="http://ha:port")
        self.assertEqual(r.notifications, ["addon#30024"])

    def test_html_instead_of_api(self):
        self.ha.raw["/api/"] = (200, "<html>Login to my proxy</html>", "text/html")
        r = self.run_ok()
        self.assertEqual(r.notifications, ["addon#30022"])

    def test_ha_busy_is_retried(self):
        self.ha.raw["/api/states/weather"] = (503, "busy", "text/plain")
        r = self.run_ok(ha_request_attempts="3")
        self.assertEqual(self.ha.hits.count(("GET", "/api/states/weather.forecast_home")), 3)
        self.assertEqual(r.notifications, ["addon#30014"])


class TestTokenProblems(ScenarioTestCase):
    def test_bad_token_asks_ha_only_once(self):
        r = self.run_ok(ha_key="eyJ.wrong.token", ha_request_attempts="5")
        self.assertEqual(r.notifications, ["addon#30011"])
        self.assertEqual(len(self.ha.hits), 1)

    def test_pasted_token_with_junk_still_works(self):
        for junk in (" %s \n", "Bearer %s", '"%s"', "%s\r\n"):
            with self.subTest(junk=junk):
                r = self.run_ok(ha_key=junk % self.ha.token)
                self.assertEqual(r.props["Weather.IsFetched"], "true")


class TestEntityProblems(ScenarioTestCase):
    def test_entity_not_found_names_it(self):
        r = self.run_ok(ha_weather_forecast_entity_id="weather.home")
        self.assertEqual(r.notifications, ["addon#30025"])

    def test_sloppy_entity_id_is_understood(self):
        r = self.run_ok(ha_weather_forecast_entity_id=" Forecast_Home ")
        self.assertEqual(r.props["Weather.IsFetched"], "true")


if __name__ == "__main__":
    unittest.main()
