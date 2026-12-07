"""Listing and removing the add-on's own logins - never anything else."""
import unittest

import _bench  # noqa: F401
from fake_ha import FakeHA
from lib.homeassistant import list_kodi_logins, parse_token_name, remove_logins, unique_token_name


class TestNames(unittest.TestCase):
    def test_round_trip(self):
        self.assertEqual(parse_token_name(unique_token_name("Kitchen", "7f3a2c")), ("Kitchen", "7f3a2c"))
        self.assertEqual(parse_token_name(unique_token_name("Living · room", "abcd")), ("Living room", "abcd"))

    def test_older_versions_and_foreign_names(self):
        self.assertEqual(parse_token_name("Kodi weather · gigabyte test · 2026-12-07 09:41"), ("gigabyte test", ""))
        self.assertEqual(parse_token_name("Kodi weather · K · #abcd · 2026-12-07 09:41 (2)"), ("K", "abcd"))
        for foreign in ("My scripts", "Kodi weather", "Kodi weather · x", None, 42, "kodi weather · K · 2026-12-07 09:41"):
            self.assertIsNone(parse_token_name(foreign), foreign)


class TestListAndRemove(unittest.TestCase):
    def setUp(self):
        self.ha = FakeHA().start()
        self.mine_old = self.ha.add_kodi_login(unique_token_name("Kitchen", "aaaa"), "2026-11-01T10:00:00+00:00")
        self.mine_now = self.ha.add_kodi_login(unique_token_name("Kitchen", "aaaa"), "2026-12-01T10:00:00+00:00")
        self.other_kodi = self.ha.add_kodi_login(unique_token_name("Bedroom", "bbbb"))
        self.untagged = self.ha.add_kodi_login("Kodi weather · gigabyte test · 2026-12-07 09:41")

    def tearDown(self):
        self.ha.stop()

    def test_lists_only_the_add_ons_own_logins(self):
        logins = list_kodi_logins(self.ha.url, self.mine_now)
        self.assertEqual(sorted((l.device, l.tag) for l in logins),
                         [("Bedroom", "bbbb"), ("Kitchen", "aaaa"), ("Kitchen", "aaaa"), ("gigabyte test", "")])
        self.assertNotIn("My scripts", [l.name for l in logins])        # hand-made token: never shown
        self.assertEqual([l.current for l in logins if l.created.startswith("2026-12-01") and l.device == "Kitchen"], [True])

    def test_removes_exactly_what_was_asked(self):
        logins = {l.created + l.device: l for l in list_kodi_logins(self.ha.url, self.mine_now)}
        old = logins["2026-11-01T10:00:00+00:00Kitchen"]
        self.assertEqual(remove_logins(self.ha.url, self.mine_now, [old.id]), 1)
        self.assertNotIn(self.mine_old, self.ha.extra_tokens)
        for still_there in (self.mine_now, self.other_kodi, self.untagged, self.ha.token):
            self.assertIn(still_there, self.ha.token_info)

    def test_never_removes_the_login_in_use(self):
        current = [l for l in list_kodi_logins(self.ha.url, self.mine_now) if l.current][0]
        self.assertEqual(remove_logins(self.ha.url, self.mine_now, [current.id]), 0)
        self.assertIn(self.mine_now, self.ha.extra_tokens)

    def test_already_gone_is_fine(self):
        self.assertEqual(remove_logins(self.ha.url, self.mine_now, ["rt-does-not-exist"]), 0)


class TestPinnedWebsocket(unittest.TestCase):
    def test_token_list_over_pinned_tls(self):
        import hashlib
        import ssl
        from lib.homeassistant._websocket import WebSocketError
        with FakeHA(tls=True) as ha:
            with open(ha.cert_path) as f:
                pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(f.read())).hexdigest()
            mine = ha.add_kodi_login(unique_token_name("Kitchen", "aaaa"))
            self.assertEqual(len(list_kodi_logins(ha.url, mine, check_ssl=pin)), 1)
            with self.assertRaises(WebSocketError):
                list_kodi_logins(ha.url, mine, check_ssl="ef" * 32)


if __name__ == "__main__":
    unittest.main()
