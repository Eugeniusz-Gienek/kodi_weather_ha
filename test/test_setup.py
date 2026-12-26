"""The 'Set up / fix weather' wizard, clicked through by a scripted user against the fake HA.
For the phone login a thread plays the phone: it reads the address off the QR screen and opens it."""
import os
import tempfile
import threading
import unittest
from unittest import mock

import requests

from _bench import run_plugin  # sets up the fake Kodi modules, keep it first
import xbmc
import xbmcaddon
import xbmcgui
from fake_ha import FakeHA, weather_state
from lib.homeassistant import find_home_assistants as real_find

NETWORK = []        # addresses where the fake network "has" a Home Assistant


def fake_find(extra, check_ssl=True):
    return real_find(list(extra), check_ssl=check_ssl, use_mdns=False, usual=list(NETWORK))


def phone_scans_the_code(window):
    """What the user's phone does: open the address shown under the QR code."""
    url = next(c.label for c in window.controls if isinstance(c, xbmcgui.ControlLabel) and c.label.startswith("http"))
    requests.get(url, timeout=30)


def presses_back(window):
    window.onAction(xbmcgui.Action(92))


class SetupTestCase(unittest.TestCase):
    def setUp(self):
        self.ha = FakeHA().start()
        NETWORK[:] = [self.ha.url]
        patcher = mock.patch("plugin._setup.find_home_assistants", fake_find)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.ha.stop()

    def start(self, answers=(), modal=None, provider="weather.ha", **settings):
        xbmc.reset()
        xbmcgui.reset()
        xbmcaddon.reset(**settings)
        xbmc.CORE_SETTINGS["weather.addon"] = provider       # Kodi's Settings > Services > Weather
        xbmcgui.ANSWERS.extend(answers)
        if modal:
            xbmcgui.MODAL_HOOK.append(modal)

    def run_wizard(self, answers=(), modal=None, provider="weather.ha", **settings):
        self.start(answers, modal, provider, **settings)
        from plugin._setup import SetupWizard
        done = SetupWizard().run()
        self.assertEqual(list(xbmcgui.ANSWERS), [], "the wizard didn't ask everything the test expected")
        return done

    def asked(self, method=None):
        return [a for a in xbmcgui.ASKED if method is None or a[0] == method]

    @property
    def settings(self):
        return xbmcaddon.SETTINGS

    def assertWorks(self):
        """After the wizard the normal weather update must work with what it saved."""
        result = run_plugin(keep_profile=True, **dict(self.settings))
        self.assertIsNone(result.error, result.error)
        self.assertEqual(result.props.get("Current.Temperature"), "3°C")


class TestFreshSetup(SetupTestCase):
    def test_from_nothing_to_weather_with_one_phone_login(self):
        done = self.run_wizard(answers=[("select", 0)], modal=phone_scans_the_code)
        self.assertTrue(done)
        self.assertEqual(self.settings["ha_server"], self.ha.url)
        self.assertIn(self.settings["ha_key"], self.ha.extra_tokens)
        self.assertEqual(self.ha.created_tokens[0][0].split(" · ")[1], "Kitchen")   # device name in token name
        self.assertEqual(self.settings["loc_title"], "Home")             # HA's own name for the place
        # Kodi only re-fetches when its weather provider setting really changes: off and on again
        self.assertEqual(xbmc.SETTING_CHANGES, [("weather.addon", ""), ("weather.addon", "weather.ha")])
        self.assertIn("Dialog.Close(addonsettings,true)", xbmc.BUILTINS)
        self.assertEqual(xbmcgui.NOTIFICATIONS, ["addon#30327"])
        self.assertEqual([a[1] for a in self.asked()], ["addon#30306"])  # ONE question: how to log in
        self.assertWorks()

    def test_through_the_settings_button_entry_point(self):
        result = run_plugin(argv=("setup",), before_run=lambda: (
            xbmcgui.ANSWERS.extend([("select", 0)]), xbmcgui.MODAL_HOOK.append(phone_scans_the_code)))
        self.assertIsNone(result.error, result.error)
        self.assertIn(xbmcaddon.SETTINGS["ha_key"], self.ha.extra_tokens)

    def test_several_home_assistants_asks_which(self):
        with FakeHA() as other:
            NETWORK[:] = [self.ha.url, other.url]
            self.run_wizard(answers=[("select", 1), ("select", 0)], modal=phone_scans_the_code)
            self.assertEqual(self.asked()[0][1], "addon#30304")
            self.assertEqual(self.settings["ha_server"], other.url)
            self.assertEqual(len(other.created_tokens), 1)

    def test_remembers_which_ha_it_is(self):
        from lib.homeassistant._discovery import Announcement
        port = int(self.ha.url.rsplit(":", 1)[1])
        announced = Announcement(instance="Dom._home-assistant._tcp.local", port=port, addresses=["127.0.0.1"],
                                 properties={"uuid": "u-dom", "location_name": "Dom"})

        def find_with_mdns(extra, check_ssl=True):
            with mock.patch("lib.homeassistant._discovery.query_mdns", return_value=[announced]):
                return real_find(list(extra), check_ssl=check_ssl, usual=[])
        with mock.patch("plugin._setup.find_home_assistants", find_with_mdns):
            self.run_wizard(answers=[("select", 1), ("input", self.ha.token)])
        self.assertEqual(self.settings["ha_uuid"], "u-dom " + self.ha.url)    # tied to the address

        from plugin._kodi_adapter import _KodiHomeAssistantWeatherPluginAdapter
        kodi = _KodiHomeAssistantWeatherPluginAdapter()
        self.assertEqual(kodi.home_assistant_uuid, "u-dom")
        kodi.set_home_assistant_url("http://192.168.0.99:8123")                 # typed in Expert settings
        self.assertEqual(kodi.home_assistant_uuid, "")                          # an unknown HA now

    def test_the_login_stays_with_its_home_assistant(self):
        """Ours is off, and the only one around is somebody else's: ask first, and don't show it our token
        (it would also count that as a failed login, and ban this Kodi after a few)."""
        from lib.homeassistant._discovery import Announcement
        port = int(self.ha.url.rsplit(":", 1)[1])
        announced = Announcement(instance="Guest._home-assistant._tcp.local", port=port, addresses=["127.0.0.1"],
                                 properties={"uuid": "u-guest", "location_name": "Guest"})

        def find_with_mdns(extra, check_ssl=True):
            with mock.patch("lib.homeassistant._discovery.query_mdns", return_value=[announced]):
                return real_find(list(extra), check_ssl=check_ssl, usual=())
        ours = dict(ha_server="http://127.0.0.1:1", ha_uuid="u-dom http://127.0.0.1:1", ha_key="our-own-token")
        with mock.patch("plugin._setup.find_home_assistants", find_with_mdns):
            self.assertFalse(self.run_wizard(answers=[("select", -1)], **ours))
            self.assertEqual((self.settings["ha_server"], self.settings["ha_key"]), ("http://127.0.0.1:1", "our-own-token"))
            self.assertFalse(self.run_wizard(answers=[("select", 0), ("select", -1)], **ours))
        self.assertEqual([a[1] for a in self.asked()], ["addon#30304", "addon#30306"])     # which one, then: log in
        self.assertEqual(self.settings["ha_key"], "")
        self.assertEqual([hit for hit in self.ha.hits if "/api/" in str(hit)], [])

    def test_another_ha_forgets_the_trusted_certificate(self):
        from plugin._kodi_adapter import _KodiHomeAssistantWeatherPluginAdapter
        self.start(ha_server="https://old:8123", ha_uuid="u-old https://old:8123", ha_cert_pin="ab" * 32)
        kodi = _KodiHomeAssistantWeatherPluginAdapter()
        kodi.move_home_assistant("https://192.168.0.7:8123")                    # same HA, new IP
        self.assertEqual((kodi.home_assistant_uuid, kodi.certificate_pin), ("u-old", "ab" * 32))
        kodi.use_home_assistant("https://192.168.0.7:8123", "u-old")            # picked it again in setup
        self.assertEqual(kodi.certificate_pin, "ab" * 32)
        kodi.use_home_assistant("https://other:8123", "u-other")                # really another one
        self.assertEqual((kodi.home_assistant_uuid, kodi.certificate_pin), ("u-other", ""))

    def test_nothing_found_so_the_address_is_typed(self):
        NETWORK[:] = []
        typed = self.ha.url.replace("http://", "")
        self.run_wizard(answers=[("input", typed), ("select", 0)], modal=phone_scans_the_code)
        self.assertEqual(self.settings["ha_server"], self.ha.url)

    def test_https_typed_but_only_http_there(self):
        """Never from https to http without a yes: the token would travel without encryption."""
        NETWORK[:] = []
        https = self.ha.url.replace("http://", "https://")
        self.run_wizard(answers=[("input", https), ("yesno", False), ("input", https), ("yesno", True), ("select", 0)],
                        modal=phone_scans_the_code)
        self.assertEqual(self.asked("yesno")[0], ("yesno", "addon#30378"))
        self.assertEqual(self.settings["ha_server"], self.ha.url)

    def test_https_in_the_settings_but_only_http_there(self):
        https = self.ha.url.replace("http://", "https://")
        ok = dict(ha_server=https, ha_key=self.ha.token, ha_weather_forecast_entity_id="weather.forecast_home")
        self.assertFalse(self.run_wizard(answers=[("yesno", False)], **ok))
        self.assertEqual(self.settings["ha_server"], https)
        self.assertEqual([hit for hit in self.ha.hits if "/api/" in str(hit)], [])
        self.assertTrue(self.run_wizard(answers=[("yesno", True)], **ok))
        self.assertEqual(self.settings["ha_server"], self.ha.url)
        self.assertWorks()

    def test_found_somewhere_else_but_only_with_http(self):
        ok = dict(ha_server="https://127.0.0.1:1", ha_key=self.ha.token, ha_weather_forecast_entity_id="weather.forecast_home")
        self.assertFalse(self.run_wizard(answers=[("yesno", False)], **ok))
        self.assertEqual(self.settings["ha_server"], "https://127.0.0.1:1")
        self.assertTrue(self.run_wizard(answers=[("yesno", True)], **ok))
        self.assertEqual(self.settings["ha_server"], self.ha.url)

    def test_wrong_address_then_right_one(self):
        NETWORK[:] = []
        self.run_wizard(answers=[("input", "http://127.0.0.1:1"), ("input", self.ha.url), ("select", 0)],
                        modal=phone_scans_the_code)
        self.assertIn(("ok", "addon#30021"), self.asked())        # "can't reach" between the two tries
        self.assertEqual(self.settings["ha_server"], self.ha.url)

    def test_no_weather_provider_chosen_yet_becomes_this_one_silently(self):
        self.run_wizard(answers=[("select", 1), ("input", self.ha.token)], provider="")
        self.assertEqual(xbmc.SETTING_CHANGES, [("weather.addon", "weather.ha")])
        self.assertEqual(self.asked("yesno"), [])

    def test_another_weather_provider_is_only_replaced_when_the_user_agrees(self):
        self.run_wizard(answers=[("select", 1), ("input", self.ha.token), ("yesno", True)], provider="weather.multi")
        self.assertEqual(xbmc.CORE_SETTINGS["weather.addon"], "weather.ha")
        self.run_wizard(answers=[("select", 1), ("input", self.ha.token), ("yesno", False)], provider="weather.multi")
        self.assertEqual(xbmc.CORE_SETTINGS["weather.addon"], "weather.multi")
        self.assertEqual(xbmcgui.NOTIFICATIONS, [])          # no "weather on its way" - it isn't

    def test_typed_token(self):
        self.run_wizard(answers=[("select", 1), ("input", "  Bearer %s\n" % self.ha.token)])
        self.assertEqual(self.settings["ha_key"], self.ha.token)
        self.assertWorks()

    def test_token_from_a_file(self):
        path = os.path.join(tempfile.mkdtemp(), "token.txt")
        with open(path, "w") as f:
            f.write("\n  %s  \n" % self.ha.token)
        self.run_wizard(answers=[("select", 2), ("browseSingle", path)])
        self.assertEqual(self.settings["ha_key"], self.ha.token)

    def test_empty_token_file_says_so_and_asks_again(self):
        path = os.path.join(tempfile.mkdtemp(), "empty.txt")
        open(path, "w").close()
        self.run_wizard(answers=[("select", 2), ("browseSingle", path), ("select", -1)])
        self.assertIn(("ok", "addon#30328"), self.asked())


class TestDistractedUser(SetupTestCase):
    def test_qr_screen_waits_hours_not_minutes(self):
        from plugin._phone_dialog import WAIT_FOR_PHONE
        self.assertGreaterEqual(WAIT_FOR_PHONE, 6 * 60 * 60)

    def test_weather_updates_stay_quiet_while_setup_is_open(self):
        seen = {}

        def meanwhile_kodi_refreshes_the_weather(window):
            # HA is "away" for this update; setup is still on screen
            from plugin import KodiHomeAssistantWeatherPlugin
            xbmcaddon.SETTINGS["ha_server"], saved = "http://127.0.0.1:1", xbmcaddon.SETTINGS["ha_server"]
            KodiHomeAssistantWeatherPlugin()
            seen["notifications"] = list(xbmcgui.NOTIFICATIONS)
            seen["setup_flag"] = xbmcgui.Window(10000).getProperty("weather.ha.setup_open")
            xbmcaddon.SETTINGS["ha_server"] = saved
            phone_scans_the_code(window)

        self.run_wizard(answers=[("select", 0)], modal=meanwhile_kodi_refreshes_the_weather,
                        ha_server=self.ha.url, ha_key="")
        self.assertEqual(seen["notifications"], [])
        self.assertTrue(seen["setup_flag"])
        self.assertEqual(xbmcgui.Window(10000).getProperty("weather.ha.setup_open"), "")    # cleared at the end

    def test_a_crashed_setup_does_not_silence_notifications_for_ever(self):
        import time
        self.start()
        xbmcgui.Window(10000).setProperty("weather.ha.setup_open", str(time.time() - 13 * 60 * 60))
        from plugin import KodiHomeAssistantWeatherPlugin
        xbmcaddon.SETTINGS.update(ha_server="http://127.0.0.1:1", ha_key="x", ha_request_attempts="1")
        KodiHomeAssistantWeatherPlugin()
        self.assertEqual(xbmcgui.NOTIFICATIONS, ["addon#30021"])


class TestRepairs(SetupTestCase):
    def configured(self, **overrides):
        settings = {"ha_server": self.ha.url, "ha_key": self.ha.token}
        settings.update(overrides)
        return settings

    def test_everything_works_and_nothing_to_change(self):
        self.assertTrue(self.run_wizard(answers=[("select", -1)], **self.configured()))
        self.assertEqual(self.asked()[0][1], "addon#30317")
        self.assertEqual(xbmc.SETTING_CHANGES, [])

    def test_renamed_entity_with_no_real_choice_is_fixed_silently(self):
        self.run_wizard(**self.configured(ha_weather_forecast_entity_id="weather.old_name"))
        self.assertEqual(self.settings["ha_weather_forecast_entity_id"], "weather.forecast_home")
        self.assertEqual(self.asked(), [])
        self.assertWorks()

    def test_renamed_entity_with_a_real_choice_asks(self):
        other = weather_state("sunny")
        other["attributes"]["friendly_name"] = "Balcony"
        self.ha.entities["weather.balcony"] = other
        self.run_wizard(answers=[("select", 0)], **self.configured(ha_weather_forecast_entity_id="weather.gone"))
        self.assertEqual(self.asked()[0][2], ["Balcony", "Forecast Home"])
        self.assertEqual(self.settings["ha_weather_forecast_entity_id"], "weather.balcony")

    def test_another_weather_source_on_request(self):
        other = weather_state("sunny")
        other["attributes"]["friendly_name"] = "Balcony"
        self.ha.entities["weather.balcony"] = other
        self.run_wizard(answers=[("select", 1), ("select", 0)], **self.configured())
        self.assertEqual(self.settings["ha_weather_forecast_entity_id"], "weather.balcony")

    def test_token_deleted_in_ha_means_log_in_again(self):
        self.run_wizard(answers=[("select", 0)], modal=phone_scans_the_code, **self.configured(ha_key="eyJ.deleted.token"))
        self.assertIn(self.settings["ha_key"], self.ha.extra_tokens)

    def test_wrong_typed_token_is_reported_then_user_gives_up(self):
        done = self.run_wizard(answers=[("select", 1), ("input", "eyJ.still.wrong"), ("select", -1)],
                               **self.configured(ha_key="eyJ.deleted.token"))
        self.assertFalse(done)
        self.assertIn(("ok", "addon#30323"), self.asked())

    def test_back_on_the_qr_screen_goes_back_to_the_choice(self):
        done = self.run_wizard(answers=[("select", 0), ("select", -1)], modal=presses_back,
                               **self.configured(ha_key=""))
        self.assertFalse(done)
        self.assertEqual(self.ha.created_tokens, [])

    def test_log_in_again_on_request(self):
        self.run_wizard(answers=[("select", 2), ("select", 0)], modal=phone_scans_the_code, **self.configured())
        self.assertIn(self.settings["ha_key"], self.ha.extra_tokens)

    def test_weather_down_right_now_but_user_keeps_it(self):
        self.ha.entities["weather.forecast_home"]["state"] = "unavailable"
        self.assertTrue(self.run_wizard(answers=[("select", 0)], **self.configured()))
        self.assertIn("not working right now", "".join(self.asked()[0][2]).replace("addon#30315", "not working right now"))
        self.assertEqual(self.settings["ha_weather_forecast_entity_id"], "weather.forecast_home")

    def test_ha_refuses_the_phone_login(self):
        self.ha.raw["/auth/token"] = (400, {"error": "invalid_grant"}, "application/json")
        done = self.run_wizard(answers=[("select", 0), ("select", -1)], modal=phone_scans_the_code,
                               **self.configured(ha_key=""))
        self.assertFalse(done)
        self.assertIn(("ok", "addon#30323"), self.asked())

    def test_home_assistant_without_weather(self):
        del self.ha.entities["weather.forecast_home"]
        self.assertFalse(self.run_wizard(**self.configured()))
        self.assertEqual(self.asked(), [("ok", "addon#30316")])

    def test_home_assistant_not_set_up_yet(self):
        self.ha.onboarded = False
        self.assertFalse(self.run_wizard(**self.configured()))
        self.assertEqual(self.asked(), [("ok", "addon#30322")])

    def test_custom_location_title_is_kept(self):
        self.run_wizard(**self.configured(ha_weather_forecast_entity_id="weather.x", loc_title="Kitchen window"))
        self.assertEqual(self.settings["loc_title"], "Kitchen window")


class TestCertificates(unittest.TestCase):
    """HA with its own certificate: trust exactly that one - checks stay on."""

    def setUp(self):
        self.ha = FakeHA(tls=True).start()
        NETWORK[:] = []
        patcher = mock.patch("plugin._setup.find_home_assistants", fake_find)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.ha.stop()

    def wizard(self, answers, **settings):
        xbmc.reset()
        xbmcgui.reset()
        xbmcaddon.reset(**settings)
        xbmcgui.ANSWERS.extend(answers)
        from plugin._setup import SetupWizard
        return SetupWizard().run()

    @property
    def fingerprint(self):
        import hashlib
        import ssl
        with open(self.ha.cert_path) as f:
            return hashlib.sha256(ssl.PEM_cert_to_DER_cert(f.read())).hexdigest()

    def test_http_typed_https_spoken_trust_this_certificate(self):
        self.assertTrue(self.wizard([("yesno", True)], ha_server=self.ha.url.replace("https://", "http://"),
                                    ha_key=self.ha.token))
        self.assertEqual(xbmcaddon.SETTINGS["ha_server"], self.ha.url)                 # https found by itself
        self.assertEqual(xbmcaddon.SETTINGS["ha_cert_pin"], self.fingerprint)          # exactly this certificate
        self.assertEqual(xbmcaddon.SETTINGS["ha_check_ssl"], "true")                   # checks stay on
        question = xbmcgui.ASKED[0][1]
        self.assertTrue(question.startswith("addon#30357\n"), question)
        self.assertEqual(xbmcgui.YESNO_OPTIONS[0]["yeslabel"], "addon#30360")
        weather = run_plugin(keep_profile=True, **dict(xbmcaddon.SETTINGS))            # the weather works pinned
        self.assertEqual(weather.props.get("Current.Temperature"), "3°C")

    def test_changed_certificate_is_asked_about_again(self):
        self.assertTrue(self.wizard([("yesno", True)], ha_server=self.ha.url, ha_key=self.ha.token,
                                    ha_cert_pin="ab" * 32))
        self.assertTrue(xbmcgui.ASKED[0][1].startswith("addon#30358\n"))
        self.assertEqual(xbmcaddon.SETTINGS["ha_cert_pin"], self.fingerprint)

    def test_not_trusting_changes_nothing(self):
        self.assertFalse(self.wizard([("yesno", False)], ha_server=self.ha.url, ha_key=self.ha.token))
        self.assertEqual(xbmcaddon.SETTINGS.get("ha_cert_pin", ""), "")

    def test_wrong_pin_is_never_accepted_by_the_weather_update(self):
        weather = run_plugin(ha_server=self.ha.url, ha_key=self.ha.token, ha_cert_pin="ab" * 32)
        self.assertEqual(weather.props.get("Current.Temperature", ""), "")
        self.assertIn("addon#30023", weather.notifications)

    def test_pin_dropped_once_the_certificate_is_publicly_trusted(self):
        import os
        with mock.patch.dict(os.environ, {"REQUESTS_CA_BUNDLE": self.ha.cert_path}):
            self.assertTrue(self.wizard([("select", -1)], ha_server=self.ha.url, ha_key=self.ha.token,
                                        ha_cert_pin=self.fingerprint))
        self.assertEqual(xbmcaddon.SETTINGS["ha_cert_pin"], "")


class TestOldLogins(SetupTestCase):
    UUID = "4b6f6469-2d6b-6974-6368-656e2d626f78"

    def setUp(self):
        super().setUp()
        import hashlib
        self.kodi_profile = tempfile.mkdtemp()
        with open(os.path.join(self.kodi_profile, "guisettings.xml"), "w") as f:
            f.write('<settings version="2"><setting id="services.deviceuuid">%s</setting></settings>' % self.UUID)
        self.tag = hashlib.sha256(self.UUID.encode()).hexdigest()[:6]
        import xbmcvfs
        xbmcvfs.SPECIAL["special://profile/"] = self.kodi_profile
        self.addCleanup(xbmcvfs.SPECIAL.clear)
        from lib.homeassistant import unique_token_name
        self.mine_old = self.ha.add_kodi_login(unique_token_name("Kitchen", self.tag), "2026-11-01T10:00:00+00:00")
        self.other_kodi = self.ha.add_kodi_login(unique_token_name("Bedroom", "bbbbbb"), "2026-11-02T10:00:00+00:00")
        self.untagged = self.ha.add_kodi_login("Kodi weather \u00b7 gigabyte test \u00b7 2026-12-07 09:41",
                                               "2026-11-03T10:00:00+00:00")

    def configured(self, **overrides):
        settings = {"ha_server": self.ha.url, "ha_key": ""}
        settings.update(overrides)
        return settings

    def test_new_logins_carry_this_kodis_tag_not_its_uuid(self):
        self.run_wizard(answers=[("select", 0), ("yesno", False)], modal=phone_scans_the_code, **self.configured())
        name = self.ha.created_tokens[-1][0]
        self.assertIn("#" + self.tag, name)
        self.assertNotIn(self.UUID, name)

    def test_offers_to_remove_only_this_kodis_older_logins_default_keep(self):
        self.run_wizard(answers=[("select", 0), ("yesno", True)], modal=phone_scans_the_code, **self.configured())
        self.assertEqual(self.asked("yesno")[0][1], "addon#30336")
        self.assertEqual(xbmcgui.YESNO_OPTIONS[0], {"nolabel": "addon#30338", "yeslabel": "addon#30339",
                                                    "defaultbutton": xbmcgui.DLG_YESNO_NO_BTN})
        self.assertNotIn(self.mine_old, self.ha.token_info)                   # removed, as asked
        for kept in (self.other_kodi, self.untagged, self.ha.token):           # never even offered
            self.assertIn(kept, self.ha.token_info)
        self.assertIn(self.settings["ha_key"], self.ha.token_info)            # the new login works
        self.assertIn("addon#30356", xbmcgui.NOTIFICATIONS)

    def test_keep_means_keep(self):
        self.run_wizard(answers=[("select", 0), ("yesno", False)], modal=phone_scans_the_code, **self.configured())
        self.assertIn(self.mine_old, self.ha.token_info)

    def test_no_question_when_this_kodi_has_no_older_logins(self):
        del self.ha.token_info[self.mine_old]
        self.ha.extra_tokens.discard(self.mine_old)
        self.run_wizard(answers=[("select", 0)], modal=phone_scans_the_code, **self.configured())
        self.assertEqual(self.asked("yesno"), [])

    def test_old_logins_list_nothing_preselected_only_ticked_removed(self):
        current = self.ha.add_kodi_login(unique_name("Kitchen", self.tag), "2026-12-01T10:00:00+00:00")
        self.run_wizard(answers=[("select", 3), ("multiselect", [1])], **self.configured(ha_key=current))
        labels = self.asked("multiselect")[0][2]
        self.assertEqual(labels, [
            "Kitchen (addon#30351) \u00b7 addon#30353",
            "Bedroom (#bbbbbb) \u00b7 addon#30353",
            "gigabyte test (addon#30352) \u00b7 addon#30353",
        ])
        self.assertNotIn(self.other_kodi, self.ha.token_info)                 # the ticked one
        for kept in (self.mine_old, self.untagged, current, self.ha.token):
            self.assertIn(kept, self.ha.token_info)

    def test_old_logins_list_when_there_is_nothing(self):
        for token in (self.mine_old, self.other_kodi, self.untagged):
            del self.ha.token_info[token]
        current = self.ha.add_kodi_login(unique_name("Kitchen", self.tag))
        self.run_wizard(answers=[("select", 3)], **self.configured(ha_key=current))
        self.assertIn(("ok", "addon#30355"), self.asked())


class TestInstallationTag(unittest.TestCase):
    def test_random_tag_until_kodi_has_its_uuid_then_both_count_as_this_kodi(self):
        import hashlib
        import xbmcvfs
        xbmc.reset()
        xbmcgui.reset()
        xbmcaddon.reset()
        kodi_profile = tempfile.mkdtemp()
        xbmcvfs.SPECIAL["special://profile/"] = kodi_profile
        self.addCleanup(xbmcvfs.SPECIAL.clear)
        from plugin._kodi_adapter import _KodiHomeAssistantWeatherPluginAdapter as Adapter
        first, known = Adapter().installation_tags()
        self.assertEqual(len(first), 6)
        self.assertEqual(Adapter().installation_tags(), (first, [first]))       # kept, not re-rolled
        with open(os.path.join(kodi_profile, "guisettings.xml"), "w") as f:
            f.write('<settings version="2"><setting id="services.deviceuuid">u-1</setting></settings>')
        current, known = Adapter().installation_tags()
        self.assertEqual(current, hashlib.sha256(b"u-1").hexdigest()[:6])
        self.assertEqual(known, [first, current])


def unique_name(device, tag):
    from lib.homeassistant import unique_token_name
    return unique_token_name(device, tag)


if __name__ == "__main__":
    unittest.main()
