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


class TestOddWeatherData(ScenarioTestCase):
    def weather(self):
        return self.ha.entities["weather.forecast_home"]

    def test_weather_unavailable_or_unknown(self):
        for state in ("unavailable", "unknown", "something-new"):
            with self.subTest(state=state):
                self.weather()["state"] = state
                r = self.run_ok()
                self.assertEqual(r.props["Current.Temperature"], "3 °C")
                self.assertEqual(r.notifications, [])

    def test_wind_in_knots(self):
        self.weather()["attributes"]["wind_speed_unit"] = "kn"
        r = self.run_ok()
        self.assertEqual(r.props["Current.Wind"], "27 km/h")     # 14.4 kn, Kodi converts from km/h

    def test_fahrenheit(self):
        self.weather()["attributes"].update(temperature=37.4, temperature_unit="°F")
        r = self.run_ok()
        self.assertEqual(r.props["Current.Temperature"], "3 °C")

    def test_unknown_units_show_blank_not_wrong(self):
        self.weather()["attributes"].update(temperature_unit="°X", wind_speed_unit="parsec/h")
        r = self.run_ok()
        self.assertEqual(r.props["Current.Temperature"], "")
        self.assertEqual(r.props["Current.Wind"], "")

    def test_numbers_as_strings_and_nan(self):
        self.weather()["attributes"].update(temperature="3.4", humidity="NaN", pressure="1012", uv_index="x")
        r = self.run_ok()
        self.assertEqual(r.props["Current.Temperature"], "3 °C")
        self.assertEqual(r.props["Current.Humidity"], "")
        self.assertEqual(r.props["Current.UVIndex"], "")

    def test_missing_attributes(self):
        self.ha.entities["weather.forecast_home"] = {"state": "sunny"}
        r = self.run_ok()
        self.assertEqual(r.props["Current.Temperature"], "")
        self.assertEqual(r.props["Current.Pressure"], "")

    def test_not_a_state_object(self):
        self.ha.entities["weather.forecast_home"] = {"hello": "world"}
        r = self.run_ok()
        self.assertEqual(r.notifications, ["addon#30026"])

    def test_no_forecasts_supported(self):
        self.weather()["attributes"]["supported_features"] = 0
        r = self.run_ok()
        self.assertEqual(r.props["Current.Temperature"], "3 °C")
        self.assertNotIn(("POST", "/api/services/weather/get_forecasts"), self.ha.hits)

    def test_odd_datetimes(self):
        for i, stamp in enumerate(("2026-12-06T15:00:00Z", "2026-12-06T15:00:00.123+00:00",
                                   "2026-12-06 15:00+0100", "2026-12-06T15:00:00.1234567+00:00", "garbage", None)):
            self.ha.forecasts["hourly"][i]["datetime"] = stamp
        r = self.run_ok()
        self.assertTrue(r.props["Hourly.1.Time"])

    def test_broken_forecast_response(self):
        self.ha.raw["/api/services"] = (200, {"service_response": {"weather.other": "nope"}}, "application/json")
        r = self.run_ok()
        self.assertEqual(r.props["Current.Temperature"], "3 °C")
        self.assertEqual(r.notifications, [])

    def test_unknown_forecast_condition(self):
        self.ha.forecasts["daily"][0]["condition"] = "smoke"
        del self.ha.forecasts["hourly"][0]["condition"]
        self.run_ok()


class TestSunProblems(ScenarioTestCase):
    def test_sun_has_new_attributes(self):
        self.ha.entities["sun.sun"]["attributes"]["icon"] = "mdi:weather-night"
        r = self.run_ok()
        self.assertTrue(r.props["Today.Sunrise"])

    def test_sun_unavailable(self):
        self.ha.entities["sun.sun"] = {"state": "unavailable", "attributes": {}}
        r = self.run_ok()
        self.assertEqual(r.props["Today.Sunrise"], "")
        self.assertEqual(r.props["Current.Temperature"], "3 °C")

    def test_sun_entity_missing_is_not_an_error(self):
        del self.ha.entities["sun.sun"]
        r = self.run_ok()
        self.assertEqual(r.props["Current.Temperature"], "3 °C")
        self.assertEqual(r.notifications, [])

    def test_sun_setting_left_empty(self):
        r = self.run_ok(ha_sun_entity_id="")
        self.assertEqual(r.props["Current.Temperature"], "3 °C")


if __name__ == "__main__":
    unittest.main()
