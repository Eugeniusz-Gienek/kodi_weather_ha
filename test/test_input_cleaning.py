import unittest

from lib.homeassistant import clean_server_url, clean_token, clean_entity_id, hide_tokens


class TestCleanServerUrl(unittest.TestCase):
    def test_variants(self):
        cases = {
            "http://192.168.1.10:8123": "http://192.168.1.10:8123",
            "192.168.1.10:8123": "http://192.168.1.10:8123",
            "  http://ha.local:8123/  ": "http://ha.local:8123",
            "http://ha:8123/lovelace/0?edit=1": "http://ha:8123",
            "HTTPS://My.Domain.org": "https://my.domain.org",
            '"http://ha:8123"': "http://ha:8123",
            "homeassistant.local:8123": "http://homeassistant.local:8123",
            "http://[fe80::1]:8123/": "http://[fe80::1]:8123",
            "http://my_ha-box.local.:8123": "http://my_ha-box.local.:8123",
            "http://user:secret@ha.local:8123": "http://ha.local:8123",
            "http://ha.local:8123/lovelace/0?user=me@example.com": "http://ha.local:8123",
            "http://homeassistant:8443/lovelace/0?user=me@example.com": "http://homeassistant:8443",
            "http://homeassistant:8443/x?next=me@other:99": "http://homeassistant:8443",
            "http://homeassistant:8123/x@y": "http://homeassistant:8123",
            "http://homeassistant/x@y": "http://homeassistant",
            "https://192.168.1.10/?user=me@example.com": "https://192.168.1.10",
            "http://[fe80::1]:8444/x@y": "http://[fe80::1]:8444",
            "Bearer eyJhbGciOiJIUzI1NiJ9.eyJpc3MifQ.abc": "",
            "eyJhbGciOiJIUzI1NiJ9.%s.abc" % ("x" * 80): "",      # a token in the wrong field
            "": "",
            "   ": "",
            "http://": "",
            "http://ha:port": "",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(clean_server_url(raw), expected)


class TestCleanToken(unittest.TestCase):
    def test_variants(self):
        t = "eyJhbGciOiJIUzI1NiJ9.eyJpc3MiOiJ4In0.abc_DEF-123"
        for raw in (t, " %s " % t, t + "\n", "Bearer " + t, "bearer   " + t, "Authorization: Bearer " + t,
                    '"%s"' % t, t[:20] + "\n" + t[20:], "\t%s\r\n" % t):
            with self.subTest(raw=raw):
                self.assertEqual(clean_token(raw), t)
        self.assertEqual(clean_token(""), "")
        self.assertEqual(clean_token(None), "")


class TestCleanEntityId(unittest.TestCase):
    def test_variants(self):
        self.assertEqual(clean_entity_id(" Weather.Forecast_Home ", "weather"), "weather.forecast_home")
        self.assertEqual(clean_entity_id("forecast_home", "weather"), "weather.forecast_home")
        self.assertEqual(clean_entity_id("sun", "sun"), "sun.sun")
        self.assertEqual(clean_entity_id("", "sun"), "")
        self.assertEqual(clean_entity_id("eyJhbGciOiJIUzI1NiJ9.eyJpc3MifQ.abc", "weather"), "")


class TestHideTokens(unittest.TestCase):
    TOKEN = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJpc3MiOiJhYmMifQ.s-1_g"

    def test_what_gets_hidden(self):
        self.assertEqual(hide_tokens("got %s here" % self.TOKEN), "got *** here")
        self.assertEqual(hide_tokens("got " + self.TOKEN[:45]), "got ***")              # cut off
        self.assertEqual(hide_tokens(self.TOKEN.lower()), "***")
        self.assertEqual(hide_tokens("pass: some-old-key", "some-old-key"), "pass: ***")

    def test_what_stays(self):
        for text in ("weather.forecast_home is 'sunny'", "http://eyjafjallajokull.local:8123", "", "x := y"):
            self.assertEqual(hide_tokens(text, "x"), text)


if __name__ == "__main__":
    unittest.main()
