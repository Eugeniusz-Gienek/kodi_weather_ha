"""The phone login, end to end: the test plays the phone and follows the redirects
Kodi -> HA login page -> back to Kodi, exactly like a phone browser after scanning the QR code."""
import html
import threading
import time
import unittest
from datetime import datetime

import requests
import urllib3

urllib3.disable_warnings()

import _bench  # noqa: F401  (fake Kodi modules on the path)
from fake_ha import FakeHA
from lib.homeassistant._login import LoginError, PhoneLogin, local_ip_towards, unique_token_name

NAME = "Kodi weather · Kitchen · 2026-12-06 22:40"


class LoginTestCase(unittest.TestCase):
    def setUp(self):
        self.ha = FakeHA().start()
        self.login = PhoneLogin(self.ha.url, "127.0.0.1", NAME)
        self.phone_url = self.login.start()

    def tearDown(self):
        self.login.close()
        self.ha.stop()

    def phone_opens(self, url=None):
        return requests.get(url or self.phone_url, timeout=30)

    def run_login(self, timeout=30):
        """Phone scans the code while Kodi waits - like in real life, in parallel."""
        result = {}
        waiter = threading.Thread(target=lambda: result.update(outcome=self.login.wait(timeout=timeout)))
        waiter.start()
        page = self.phone_opens()
        waiter.join(timeout + 5)
        return page, result["outcome"]


class TestHappyLogin(LoginTestCase):
    def test_new_ha_with_pkce(self):
        page, outcome = self.run_login()
        self.assertTrue(outcome.ok, outcome)
        self.assertIn("Done!", page.text)
        self.assertNotIn(outcome.token, page.text)                  # the token never goes to the phone
        self.assertIn(outcome.token, self.ha.extra_tokens)           # and it really works in HA
        self.assertEqual(self.ha.created_tokens, [(NAME, 3650)])
        self.assertEqual(len(self.ha.revoked), 1)                    # short session ended
        self.assertEqual(self.ha.refresh_tokens, {})
        self.assertEqual(outcome.token_name, NAME)

    def test_old_ha_without_pkce(self):
        self.ha.supports_pkce = False
        page, outcome = self.run_login()
        self.assertTrue(outcome.ok, outcome)

    def test_name_already_taken_gets_a_number(self):
        self.ha.created_tokens.append((NAME, 3650))
        page, outcome = self.run_login()
        self.assertTrue(outcome.ok, outcome)
        self.assertEqual(outcome.token_name, NAME + " (2)")

    def test_ping_and_long_websocket_messages(self):
        self.ha.ws_ping_first = True
        self.ha.ws_padding = 70000          # forces the 64-bit length form
        page, outcome = self.run_login()
        self.assertTrue(outcome.ok, outcome)

    def test_reloading_the_done_page_makes_no_second_token(self):
        first = self.phone_opens()                  # Kodi hasn't collected the result yet...
        again = self.phone_opens()                  # ...and the phone reloads
        self.assertIn("Done!", again.text)
        self.assertEqual(len(self.ha.created_tokens), 1)
        self.assertTrue(self.login.wait(timeout=5).ok)

    def test_nothing_stays_open_after_success(self):
        self.run_login()
        self.assertFalse(self.login._thread.is_alive())     # Kodi waits for leftover threads at script end
        time.sleep(0.5)
        with self.assertRaises(requests.exceptions.ConnectionError):
            self.phone_opens()


class TestThingsGoingWrong(LoginTestCase):
    def test_stale_link_is_refused(self):
        page = self.phone_opens(self.phone_url + "done?code=abc&state=from-an-old-qr-code")
        self.assertEqual(page.status_code, 400)
        self.assertIn("old", page.text)
        self.assertEqual(self.login.wait(timeout=0.5).error, LoginError.TIMEOUT)

    def test_nobody_logs_in(self):
        self.ha.user_logs_in = False
        page, outcome = self.run_login(timeout=1)
        self.assertEqual(outcome.error, LoginError.TIMEOUT)

    def test_kodi_gives_up_and_server_goes_away(self):
        outcome = self.login.wait(should_stop=lambda: True)
        self.assertEqual(outcome.error, LoginError.CANCELLED)
        time.sleep(0.5)
        with self.assertRaises(requests.exceptions.ConnectionError):
            self.phone_opens()

    def test_ha_refuses_the_code(self):
        self.ha.raw["/auth/token"] = (400, {"error": "invalid_grant"}, "application/json")
        page, outcome = self.run_login()
        self.assertEqual(outcome.error, LoginError.REJECTED)
        self.assertIn("didn't work", html.unescape(page.text))

    def test_websocket_fails_but_short_session_is_still_ended(self):
        self.ha.raw["/api/websocket"] = (404, "404: Not Found", "text/plain")
        page, outcome = self.run_login()
        self.assertEqual(outcome.error, LoginError.UNREACHABLE)
        self.assertEqual(len(self.ha.revoked), 1)


class TestHttpsWithOwnCertificate(unittest.TestCase):
    def login_against(self, check_ssl):
        with FakeHA(tls=True) as ha:
            login = PhoneLogin(ha.url, "127.0.0.1", NAME, check_ssl=check_ssl)
            phone_url = login.start()
            result = {}
            waiter = threading.Thread(target=lambda: result.update(outcome=login.wait(timeout=20)))
            waiter.start()
            requests.get(phone_url, timeout=30, verify=False)
            waiter.join(25)
            return result["outcome"], ha

    def test_works_over_wss_when_checking_is_off(self):
        outcome, ha = self.login_against(check_ssl=False)
        self.assertTrue(outcome.ok, outcome)
        self.assertEqual(len(ha.revoked), 1)

    def test_private_ca_trusted_via_requests_ca_bundle(self):
        """Like a home CA: requests AND the websocket must trust the same CA file."""
        import os
        from unittest import mock
        with FakeHA(tls=True) as ha:
            with mock.patch.dict(os.environ, {"REQUESTS_CA_BUNDLE": ha.cert_path}):
                login = PhoneLogin(ha.url, "127.0.0.1", NAME, check_ssl=True)
                phone_url = login.start()
                result = {}
                waiter = threading.Thread(target=lambda: result.update(outcome=login.wait(timeout=20)))
                waiter.start()
                requests.get(phone_url, timeout=30)
                waiter.join(25)
            self.assertTrue(result["outcome"].ok, result["outcome"])

    def test_pinned_certificate_works_for_requests_and_websocket(self):
        import hashlib
        import ssl
        with FakeHA(tls=True) as ha:
            with open(ha.cert_path) as f:
                pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(f.read())).hexdigest()
            for check, should_work in ((pin, True), ("cd" * 32, False)):
                login = PhoneLogin(ha.url, "127.0.0.1", NAME + check[:4], check_ssl=check)
                phone_url = login.start()
                result = {}
                waiter = threading.Thread(target=lambda: result.update(outcome=login.wait(timeout=20)))
                waiter.start()
                requests.get(phone_url, timeout=30, verify=False)
                waiter.join(25)
                self.assertEqual(result["outcome"].ok, should_work, (check[:8], result["outcome"]))

    def test_certificate_problem_is_reported(self):
        outcome, ha = self.login_against(check_ssl=True)
        self.assertEqual(outcome.error, LoginError.UNREACHABLE)
        self.assertIn("token endpoint", outcome.detail)


class TestHelpers(unittest.TestCase):
    def test_token_name(self):
        self.assertEqual(unique_token_name("Living  room\nKodi", now=datetime(2026, 12, 6, 22, 40)),
                         "Kodi weather · Living room Kodi · 2026-12-06 22:40")
        self.assertIn("· Kodi ·", unique_token_name(""))

    def test_local_ip(self):
        self.assertEqual(local_ip_towards("127.0.0.1"), "127.0.0.1")


if __name__ == "__main__":
    unittest.main()
