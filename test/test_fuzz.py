"""Throws randomly mangled Home Assistant data at the whole add-on. Nothing may escape to Kodi."""
import math
import random
import unittest

from _bench import run_plugin
from fake_ha import FakeHA, weather_state, sun_state, hourly, daily

WEIRD = [None, "", "abc", "NaN", "inf", -1, 0, 1e308, -273.16, 99999, True, [], {}, [1, 2], {"a": 1},
         "N", "nne", 361, -45, "12.5", float("nan"), "☃", "°C", "km/h", "kn", "unavailable"]
KNOWN_MESSAGES = {"addon#%d" % i for i in (30011, 30014, 30021, 30022, 30023, 30024, 30025, 30026)}


def _json_safe(value):
    return None if isinstance(value, float) and not math.isfinite(value) else value


def mangle(rng, item, rate):
    for key in list(item):
        roll = rng.random()
        if roll < rate / 2:
            del item[key]
        elif roll < rate:
            item[key] = _json_safe(rng.choice(WEIRD))
    return item


class TestFuzz(unittest.TestCase):
    def test_mangled_payloads(self):
        rng = random.Random(20261206)
        with FakeHA() as ha:
            for i in range(400):
                rate = rng.choice((0.05, 0.2, 0.5, 1.0))
                weather = weather_state(rng.choice(["sunny", "unavailable", "rainy", None, 7, "clear-night"]))
                mangle(rng, weather["attributes"], rate)
                if rng.random() < 0.1:
                    weather["attributes"] = rng.choice(WEIRD)
                sun = sun_state(rng.choice(["above_horizon", "below_horizon", "unknown", None]))
                mangle(rng, sun["attributes"], rate)
                ha.entities = {"weather.forecast_home": weather, "sun.sun": sun}
                ha.forecasts = {
                    "hourly": [mangle(rng, h, rate) for h in hourly(rng.randint(0, 30))],
                    "daily": [mangle(rng, d, rate) for d in daily(rng.randint(0, 10))],
                }
                if rng.random() < 0.05:
                    ha.forecasts["hourly"].append(rng.choice(WEIRD))
                result = run_plugin(ha_server=ha.url, ha_key=ha.token)
                with self.subTest(iteration=i):
                    self.assertIsNone(result.error, "escaped to Kodi:\n%s" % result.error)
                    self.assertTrue(set(result.notifications) <= KNOWN_MESSAGES, result.notifications)


if __name__ == "__main__":
    unittest.main()
