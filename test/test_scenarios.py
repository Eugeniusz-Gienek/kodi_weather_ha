"""End-to-end scenarios: the whole add-on against a fake Home Assistant.

The one rule every scenario checks: nothing may escape to Kodi (that is what shows users the
"script error" dialog and the PythonToCppException in the log).
"""
import unittest

from _bench import run_plugin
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


if __name__ == "__main__":
    unittest.main()
