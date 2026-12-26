"""The connection doctor against a fake Home Assistant: one clear answer for every situation."""
import unittest
from unittest import mock

import _bench  # noqa: F401  (fake Kodi modules on the path)
import requests
from fake_ha import FakeHA, weather_state
from lib.homeassistant import _http
from lib.homeassistant._doctor import Finding, diagnose


class DoctorTestCase(unittest.TestCase):
    def setUp(self):
        self.ha = FakeHA().start()

    def tearDown(self):
        self.ha.stop()

    def check(self, url=None, token=None, entity="weather.forecast_home", **kw):
        return diagnose(self.ha.url if url is None else url, self.ha.token if token is None else token, entity, **kw)


class TestFindings(DoctorTestCase):
    def test_all_good(self):
        d = self.check()
        self.assertEqual(d.finding, Finding.OK)
        self.assertEqual((d.ha_version, d.location_name), ("2026.12.1", "Home"))
        self.assertEqual([e.entity_id for e in d.weather_entities], ["weather.forecast_home"])
        self.assertTrue(d.weather_entities[0].hourly and d.weather_entities[0].daily)

    def test_bad_url(self):
        self.assertEqual(self.check(url="http://ha:port").finding, Finding.BAD_URL)
        self.assertEqual(self.check(url="   ").finding, Finding.BAD_URL)

    def test_unreachable(self):
        self.assertEqual(self.check(url="http://127.0.0.1:1").finding, Finding.UNREACHABLE)

    def test_not_home_assistant(self):
        self.ha.raw["/auth/providers"] = (200, "<html>my router</html>", "text/html")
        self.assertEqual(self.check().finding, Finding.NOT_HOME_ASSISTANT)

    def test_ha_never_set_up(self):
        self.ha.onboarded = False
        self.assertEqual(self.check().finding, Finding.NOT_ONBOARDED)

    def test_old_ha_providers_list_still_counts(self):
        self.ha.raw["/auth/providers"] = (200, [{"name": "Home Assistant Local", "type": "homeassistant"}],
                                          "application/json")
        self.assertEqual(self.check().finding, Finding.OK)

    def test_no_token_yet(self):
        self.assertEqual(self.check(token="  ").finding, Finding.NO_TOKEN)

    def test_token_rejected(self):
        self.assertEqual(self.check(token="eyJ.wrong.token").finding, Finding.TOKEN_REJECTED)

    def test_no_weather_integration(self):
        del self.ha.entities["weather.forecast_home"]
        self.assertEqual(self.check().finding, Finding.NO_WEATHER_ENTITIES)

    def test_entity_missing_lists_the_ones_that_exist_and_suggests(self):
        d = self.check(entity="weather.home")
        self.assertEqual(d.finding, Finding.ENTITY_MISSING)
        self.assertEqual(d.suggested_entity.entity_id, "weather.forecast_home")
        self.assertEqual(d.suggested_entity.name, "Forecast Home")

    def test_entity_unavailable(self):
        self.ha.entities["weather.forecast_home"]["state"] = "unavailable"
        self.assertEqual(self.check().finding, Finding.ENTITY_UNAVAILABLE)

    def test_suggestion_prefers_the_only_working_entity(self):
        broken = weather_state("unavailable")
        broken["attributes"]["friendly_name"] = "AAA broken"
        self.ha.entities["weather.broken"] = broken
        d = self.check(entity="weather.gone")
        self.assertEqual(len(d.weather_entities), 2)
        self.assertEqual(d.weather_entities[0].entity_id, "weather.forecast_home")   # working ones first
        self.assertEqual(d.suggested_entity.entity_id, "weather.forecast_home")

    def test_no_suggestion_when_it_is_really_a_choice(self):
        self.ha.entities["weather.other"] = weather_state("sunny")
        self.assertIsNone(self.check(entity="weather.gone").suggested_entity)

    def test_sloppy_input_is_cleaned(self):
        d = self.check(url=self.ha.url.replace("http://", "") + "/lovelace/0", token=" Bearer %s\n" % self.ha.token,
                       entity=" Forecast_Home ")
        self.assertEqual(d.finding, Finding.OK)


class TestWrongScheme(unittest.TestCase):
    def test_http_typed_but_ha_speaks_https(self):
        with FakeHA(tls=True) as ha:
            typed = ha.url.replace("https://", "http://")
            d = diagnose(typed, ha.token, "weather.forecast_home", check_ssl=False)
            self.assertEqual(d.finding, Finding.OK)
            self.assertEqual(d.url, ha.url)
            self.assertTrue(d.url_changed)
            d = diagnose(typed, ha.token, "weather.forecast_home")      # certificate still checked
            self.assertEqual((d.finding, d.url), (Finding.CERTIFICATE, ha.url))

    def test_https_typed_but_ha_speaks_http(self):
        with FakeHA() as ha:
            d = diagnose(ha.url.replace("http://", "https://"), ha.token, "weather.forecast_home")
            self.assertEqual((d.finding, d.url), (Finding.NOT_ENCRYPTED, ha.url))
            self.assertTrue(d.url_changed)
            self.assertEqual([hit for hit in ha.hits if "/api/" in str(hit)], [])   # the token stayed here

    def test_dropped_connection_doesnt_mean_https(self):
        """Home Assistant is just restarting: the first connection gets dropped, a moment later it answers.
        A plain http server makes an https attempt fail too, but that says nothing about certificates."""
        real, asked = _http._request, []

        def dropped_once(method, url, *args, **kwargs):
            asked.append(url)
            if len(asked) == 1:
                raise requests.exceptions.ConnectionError("Connection aborted.")
            return real(method, url, *args, **kwargs)
        with FakeHA() as ha, mock.patch("lib.homeassistant._http._request", dropped_once):
            d = diagnose(ha.url, ha.token, "weather.forecast_home")
            self.assertEqual((d.finding, d.url_changed), (Finding.UNREACHABLE, False))
            self.assertEqual(diagnose(ha.url, ha.token, "weather.forecast_home").finding, Finding.OK)

    def test_really_unreachable_stays_unreachable(self):
        d = diagnose("http://127.0.0.1:1", "x", "weather.x")
        self.assertEqual((d.finding, d.url, d.url_changed), (Finding.UNREACHABLE, "http://127.0.0.1:1", False))


class TestSelfSigned(unittest.TestCase):
    def test_certificate(self):
        with FakeHA(tls=True) as ha:
            self.assertEqual(diagnose(ha.url, ha.token, "weather.forecast_home").finding, Finding.CERTIFICATE)
            self.assertEqual(diagnose(ha.url, ha.token, "weather.forecast_home", check_ssl=False).finding, Finding.OK)


if __name__ == "__main__":
    unittest.main()
