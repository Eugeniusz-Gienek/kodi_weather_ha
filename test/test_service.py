"""The background service against the fake Kodi and the fake Home Assistant, with a clock the test
turns by hand. The rules: fix quietly what can be fixed, ask only on an idle home screen, at most once
per Kodi start, and mention unfixable problems only once they have lasted a while."""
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
from lib.homeassistant import Diagnosis, Finding, WeatherEntity, _http, find_home_assistants as real_find
from lib.homeassistant._discovery import Announcement

IDLE = {"Window.IsActive(home)", "System.IdleTime(10)"}
DEAD = "http://127.0.0.1:1"
HOME_WINDOW = 10000


class Clock:
    def __init__(self):
        self.now = 1000000.0

    def __call__(self):
        return self.now


class LiveSettings:
    """The same tests once more with a Kodi that shows changed settings also to those who read them before."""
    def setUp(self):
        super().setUp()
        patcher = mock.patch("xbmcaddon.Addon.LIVE", True)
        patcher.start()
        self.addCleanup(patcher.stop)


class ServiceTestCase(unittest.TestCase):
    def setUp(self):
        self.ha = FakeHA().start()
        self.addCleanup(self.ha.stop)
        self.announced = []         # Home Assistants answering on mDNS
        self.network = []           # found without mDNS (the usual addresses)
        self.answers = []           # what the user answers, in order (None: playback closed the question)
        self.questions = []
        for target, fake in (("lib.homeassistant._discovery.query_mdns", lambda *a, **k: list(self.announced)),
                             ("plugin._service.find_home_assistants",
                              lambda extra, check_ssl=True: real_find(list(extra), check_ssl=check_ssl,
                                                                      usual=list(self.network)))):
            patcher = mock.patch(target, fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def announce(self, uuid="u-dom", ha=None):
        port = int((ha or self.ha).url.rsplit(":", 1)[1])
        self.announced.append(Announcement(instance="Dom._home-assistant._tcp.local", port=port,
                                           addresses=["127.0.0.1"], properties={"uuid": uuid, "location_name": "Dom"}))

    def fake_ask(self, heading, message, yes_label, no_label, while_waiting=None):
        self.questions.append((message, yes_label))
        return self.answers.pop(0) if self.answers else False

    def start(self, provider="weather.ha", idle=True, **settings):
        xbmc.reset()
        xbmcgui.reset()
        xbmcaddon.reset(**settings)
        xbmc.CORE_SETTINGS["weather.addon"] = provider
        xbmc.STATE["conditions"] = set(IDLE) if idle else set()
        self.clock = Clock()
        return self.kodi_starts()

    def kodi_starts(self):
        """A (re)start of Kodi: settings and the add-on's data folder stay, everything else is new."""
        from plugin._service import WeatherService
        xbmcgui.WINDOWS.clear()
        self.service = WeatherService(clock=self.clock, ask=self.fake_ask)
        return self.service

    def run_for(self, seconds, step=5):
        end = self.clock.now + seconds
        while self.clock.now < end:
            self.clock.now += step
            self.service.tick()
        self.assertEqual(xbmc.SETTING_CHANGES, [], "Kodi's own settings are none of the service's business")

    def asked(self):
        return [q for q, _ in self.questions]

    @property
    def settings(self):
        return xbmcaddon.SETTINGS

    def ok_settings(self, **extra):
        settings = {"ha_server": self.ha.url, "ha_key": self.ha.token}
        settings.update(extra)
        return settings


class TestQuietFixes(ServiceTestCase):
    def test_all_well_means_silence(self):
        self.announce()
        self.start(**self.ok_settings())
        self.run_for(60 * 60)
        self.assertEqual(self.questions, [])
        self.assertEqual(xbmcgui.NOTIFICATIONS, [])
        self.assertEqual(self.settings["ha_uuid"], "u-dom " + self.ha.url)  # learned which HA it is
        hits = len(self.ha.hits)
        self.run_for(60 * 60)
        self.assertEqual(len(self.ha.hits), hits, "nothing wrong: no need to keep asking HA")

    def test_follows_home_assistant_to_its_new_address(self):
        self.announce()
        self.start(**self.ok_settings(ha_server=DEAD, ha_uuid="u-dom " + DEAD))
        self.run_for(35)
        self.assertEqual(self.settings["ha_server"], self.ha.url)
        self.assertEqual(self.settings["ha_uuid"], "u-dom " + self.ha.url)
        self.assertIn("Weather.Refresh", xbmc.BUILTINS)
        self.assertEqual((self.questions, xbmcgui.NOTIFICATIONS), ([], []))

    def test_never_follows_another_home_assistant(self):
        self.announce(uuid="u-neighbour")
        self.start(**self.ok_settings(ha_server=DEAD, ha_uuid="u-dom " + DEAD))
        self.run_for(35)
        self.assertEqual(self.settings["ha_server"], DEAD)

    def test_without_knowing_which_ha_nothing_is_moved(self):
        self.announce()
        self.start(**self.ok_settings(ha_server=DEAD))
        self.run_for(35)
        self.assertEqual(self.settings["ha_server"], DEAD)

    def test_renamed_weather_entity_when_there_is_only_one(self):
        self.start(**self.ok_settings(ha_weather_forecast_entity_id="weather.old_name"))
        self.run_for(35)
        self.assertEqual(self.settings["ha_weather_forecast_entity_id"], "weather.forecast_home")
        self.assertEqual(self.questions, [])
        self.assertIn("Weather.Refresh", xbmc.BUILTINS)

    def test_own_fixes_dont_count_as_the_user_changing_settings(self):
        self.start(**self.ok_settings(ha_weather_forecast_entity_id="weather.old_name"))
        self.run_for(35)
        self.service.settings_changed()     # Kodi tells the service about the setting it just saved
        hits = len(self.ha.hits)
        self.run_for(60)
        self.assertEqual(len(self.ha.hits), hits)


    def test_https_now(self):
        with FakeHA(tls=True) as secure:
            http = secure.url.replace("https://", "http://")
            self.start(**self.ok_settings(ha_server=http, ha_key=secure.token, ha_check_ssl="false"))
            self.run_for(35)
            self.assertEqual(self.settings["ha_server"], secure.url)
            self.assertEqual(self.questions, [])


class TestWeatherUpdateFixesItself(ServiceTestCase):
    """A failed weather update repairs what it can and tries again, so Kodi gets the weather from the very
    update it asked for - without anybody touching Kodi's settings to make it ask again."""
    def update(self, **settings):
        result = run_plugin(ha_request_attempts="1", **settings)
        self.assertIsNone(result.error, result.error)
        self.assertEqual(xbmc.SETTING_CHANGES, [])
        self.assertNotIn("Weather.Refresh", xbmc.BUILTINS)
        return result

    def assertFixed(self, result):
        self.assertEqual(result.props.get("Weather.IsFetched"), "true")
        self.assertTrue(result.props["Current.Temperature"])
        self.assertEqual(result.notifications, [])

    def assertLeftAlone(self, result, setting, value):
        self.assertEqual(self.settings[setting], value)
        self.assertNotEqual(result.props.get("Weather.IsFetched"), "true")

    def test_home_assistant_has_a_new_address(self):
        self.announce()
        self.assertFixed(self.update(**self.ok_settings(ha_server=DEAD, ha_uuid="u-dom " + DEAD)))
        self.assertEqual(self.settings["ha_server"], self.ha.url)
        self.assertEqual(self.settings["ha_uuid"], "u-dom " + self.ha.url)

    def test_https_now(self):
        with FakeHA(tls=True) as secure:
            http = secure.url.replace("https://", "http://")
            self.assertFixed(self.update(ha_server=http, ha_key=secure.token, ha_check_ssl="false"))
            self.assertEqual(self.settings["ha_server"], secure.url)

    def test_the_service_was_faster(self):
        """Seen on a real Kodi: the service fixed the address while the update was still trying the old one.
        Then there's nothing left to fix, but the update has to try again all the same."""
        real = _http._request

        def fixed_meanwhile(method, url, *args, **kwargs):
            if url.startswith(DEAD):
                self.settings["ha_server"] = self.ha.url
            return real(method, url, *args, **kwargs)
        with mock.patch("lib.homeassistant._http._request", fixed_meanwhile):
            result = run_plugin(**self.ok_settings(ha_server=DEAD, ha_request_attempts="5", logEnabled="false"))
        self.assertFixed(result)
        self.assertLessEqual(sum(xbmc.WAITS), 1)            # not 15 more seconds with the old address
        self.assertFalse([m for level, m in xbmc.LOG if level >= xbmc.LOGERROR], xbmc.LOG)
        self.assertTrue(result.logged("Weather updated successfully"))      # after a problem the log says how it ended

    def test_the_user_corrects_it_during_the_update(self):
        """Also for those who don't want any repairs: nobody should have to press refresh after that."""
        real = _http._request
        for mistake in (dict(ha_server=DEAD), dict(ha_key="old"), dict(ha_weather_forecast_entity_id="weather.typo")):
            with self.subTest(mistake=mistake):
                right = self.ok_settings(ha_fix_by_itself="false", ha_weather_forecast_entity_id="weather.forecast_home")

                def corrected_meanwhile(method, url, *args, **kwargs):
                    self.settings.update(right)
                    return real(method, url, *args, **kwargs)
                with mock.patch("lib.homeassistant._http._request", corrected_meanwhile):
                    self.assertFixed(self.update(**dict(right, **mistake)))

    def test_a_correction_is_never_undone(self):
        """The update has read the old settings. While it repairs the address, the user corrects the login."""
        self.announce()
        real = _http._request

        def corrected_meanwhile(method, url, *args, **kwargs):
            if url.startswith(DEAD):
                self.settings.update(ha_key=self.ha.token, loc_title="Kitchen")
            return real(method, url, *args, **kwargs)
        with mock.patch("lib.homeassistant._http._request", corrected_meanwhile):
            result = self.update(**self.ok_settings(ha_server=DEAD, ha_uuid="u-dom " + DEAD, ha_key="old"))
        self.assertFixed(result)
        self.assertEqual((self.settings["ha_server"], self.settings["ha_key"], self.settings["loc_title"]),
                         (self.ha.url, self.ha.token, "Kitchen"))

    def test_a_correction_during_the_repair_counts(self):
        """The service is just looking for the Home Assistant from the old address."""
        self.start(**self.ok_settings(ha_server=DEAD, ha_uuid="u-dom " + DEAD))

        def corrected_meanwhile(uuid, check_ssl):
            self.settings.update(ha_server="http://my-own-choice:8123")
            return mock.Mock(url=self.ha.url, uuid=uuid, finding=Finding.OK)
        with mock.patch("plugin._healing.find_by_uuid", corrected_meanwhile):
            self.run_for(35)
        self.assertEqual(self.settings["ha_server"], "http://my-own-choice:8123")

    def test_home_assistant_is_back_a_moment_later(self):
        real, asked = _http._request, []

        def just_restarted(method, url, *args, **kwargs):
            asked.append(url)
            if len(asked) == 1:
                raise requests.exceptions.ConnectionError("Connection aborted.")
            return real(method, url, *args, **kwargs)
        with mock.patch("lib.homeassistant._http._request", just_restarted):
            self.assertFixed(self.update(**self.ok_settings()))

    def test_it_stops_after_the_second_try(self):
        self.ha.raw["/api/states/weather."] = (200, "broken", "text/plain")
        self.assertLeftAlone(self.update(**self.ok_settings()), "ha_server", self.ha.url)
        self.assertEqual(self.ha.hits.count(("GET", "/api/states/weather.forecast_home")), 2)

    def test_never_from_https_to_http(self):
        """Somebody in between could break https on purpose, so that the token gets sent without encryption."""
        https = self.ha.url.replace("http://", "https://")
        self.assertLeftAlone(self.update(**self.ok_settings(ha_server=https)), "ha_server", https)
        self.assertEqual([hit for hit in self.ha.hits if "/api/" in str(hit)], [])
        self.start(**self.ok_settings(ha_server=https))
        self.run_for(35)
        self.assertEqual(self.settings["ha_server"], https)
        self.assertEqual([hit for hit in self.ha.hits if "/api/" in str(hit)], [])
        self.assertEqual(self.asked(), ["addon#30370"])         # but it can be fixed with one click

    def test_not_even_when_it_moved(self):
        self.announce()
        dead = DEAD.replace("http://", "https://")
        self.assertLeftAlone(self.update(**self.ok_settings(ha_server=dead, ha_uuid="u-dom " + dead)), "ha_server", dead)
        self.assertEqual([hit for hit in self.ha.hits if "/api/" in str(hit)], [])

    def test_weather_got_renamed(self):
        self.assertFixed(self.update(**self.ok_settings(ha_weather_forecast_entity_id="weather.old_name")))
        self.assertEqual(self.settings["ha_weather_forecast_entity_id"], "weather.forecast_home")

    def test_nothing_is_switched_while_home_assistant_is_starting(self):
        """Not everything is there yet: the right weather may turn up in a minute."""
        self.ha.raw["/api/config"] = (200, {"version": "2026.12.1", "location_name": "Dom", "state": "STARTING"},
                                      "application/json")
        settings = self.ok_settings(ha_weather_forecast_entity_id="weather.from_yaml")
        self.assertLeftAlone(self.update(**settings), "ha_weather_forecast_entity_id", "weather.from_yaml")
        self.start(**settings)
        self.run_for(35)
        self.assertEqual(self.settings["ha_weather_forecast_entity_id"], "weather.from_yaml")
        self.assertEqual(self.questions, [])
        self.ha.raw["/api/config"][1]["state"] = "RUNNING"          # it's really gone
        self.run_for(4 * 60)
        self.assertEqual(self.settings["ha_weather_forecast_entity_id"], "weather.forecast_home")

    def test_never_follows_another_home_assistant(self):
        self.announce(uuid="u-neighbour")
        self.assertLeftAlone(self.update(**self.ok_settings(ha_server=DEAD, ha_uuid="u-dom " + DEAD)),
                             "ha_server", DEAD)

    def test_experts_who_want_to_be_asked(self):
        self.announce()
        self.assertLeftAlone(self.update(ha_fix_by_itself="false", **self.ok_settings(
            ha_server=DEAD, ha_uuid="u-dom " + DEAD)), "ha_server", DEAD)

    def test_not_while_somebody_is_changing_the_settings(self):
        self.announce()
        for busy in (lambda: xbmc.STATE["conditions"].add("Window.IsActive(addonsettings)"),
                     lambda: xbmcgui.Window(HOME_WINDOW).setProperty("weather.ha.setup_open", str(time.time()))):
            self.assertLeftAlone(self.update(before_run=busy, **self.ok_settings(
                ha_server=DEAD, ha_uuid="u-dom " + DEAD)), "ha_server", DEAD)

    def test_what_it_cant_fix_goes_the_usual_way(self):
        result = self.update(**self.ok_settings(ha_key="no-longer-valid"))
        self.assertEqual(result.notifications, ["addon#30011"])


class TestWeatherUpdateFixesItselfLive(LiveSettings, TestWeatherUpdateFixesItself):
    pass


class TestExpertsWhoWantToBeAsked(ServiceTestCase):
    """'Fix problems by itself' off: nothing is changed behind their back, it becomes a question."""
    def start(self, **settings):
        return super().start(ha_fix_by_itself="false", **settings)

    def test_moved_home_assistant_is_not_followed_but_offered(self):
        self.announce()
        self.network = [self.ha.url]
        self.start(**self.ok_settings(ha_server=DEAD, ha_uuid="u-dom " + DEAD))
        self.run_for(40 * 60)
        self.assertEqual(self.settings["ha_server"], DEAD)
        self.assertEqual(self.asked(), ["addon#30369"])

    def test_https_switch_is_asked_about(self):
        with FakeHA(tls=True) as secure:
            http = secure.url.replace("https://", "http://")
            self.start(**self.ok_settings(ha_server=http, ha_key=secure.token, ha_check_ssl="false"))
            self.run_for(35)
            self.assertEqual(self.settings["ha_server"], http)
            self.assertEqual(self.asked(), ["addon#30370"])

    def test_renamed_weather_is_asked_about(self):
        self.start(**self.ok_settings(ha_weather_forecast_entity_id="weather.old_name"))
        self.run_for(5 * 60)
        self.assertEqual(self.settings["ha_weather_forecast_entity_id"], "weather.old_name")
        self.assertEqual(self.asked(), ["addon#30371"])

    def test_nothing_is_written(self):
        self.announce()
        self.start(**self.ok_settings())
        before = dict(self.settings)
        self.run_for(60 * 60)
        self.assertEqual(self.settings, before)
        self.assertEqual(self.questions, [])


class TestQuestions(ServiceTestCase):
    def test_rejected_login_is_asked_once_when_nobody_is_busy(self):
        self.start(idle=False, **self.ok_settings(ha_key="no-longer-valid"))
        self.run_for(35)
        self.assertIsNone(self.service.question, "one failed check could be a hiccup")
        self.run_for(4 * 60)
        self.assertEqual(self.service.question, 30366)
        self.assertEqual(self.questions, [], "not while someone is using Kodi")
        xbmc.STATE["conditions"] = set(IDLE)
        self.run_for(5)
        self.assertEqual(self.questions, [("addon#30366", "addon#30364")])
        self.run_for(2 * 60 * 60)
        self.assertEqual(len(self.questions), 1, "'Not now' means until the next Kodi start")
        self.assertEqual(xbmcgui.NOTIFICATIONS, [], "and no notifications about it either")

        self.kodi_starts()
        self.run_for(5 * 60)
        self.assertEqual(self.asked(), ["addon#30366"] * 2)

    def test_yes_opens_setup_right_at_the_fix(self):
        self.answers = [True]
        self.start(**self.ok_settings(ha_key="no-longer-valid"))
        self.run_for(5 * 60)
        self.assertIn("RunScript(weather.ha,setup,fix)", xbmc.BUILTINS)

    def test_a_question_closed_by_playback_is_asked_again(self):
        self.answers = [None, False]
        self.start(**self.ok_settings(ha_key="no-longer-valid"))
        self.run_for(5 * 60)
        self.assertEqual(self.asked(), ["addon#30366"] * 2)

    def test_not_while_setup_is_open(self):
        self.start(**self.ok_settings(ha_key="no-longer-valid"))
        xbmcgui.Window(HOME_WINDOW).setProperty("weather.ha.setup_open", str(time.time()))
        self.run_for(10 * 60)
        self.assertEqual(self.questions, [])

    def test_no_popups_at_all_for_experts_who_said_so(self):
        self.start(**self.ok_settings(ha_key="no-longer-valid", ha_server=DEAD, errNotInform="true"))
        self.run_for(3 * 60 * 60)
        self.assertEqual((self.questions, xbmcgui.NOTIFICATIONS), ([], []))

    def test_set_up_offered_on_a_few_kodi_starts_then_left_alone(self):
        self.start(provider="")
        for _ in range(5):
            self.run_for(35)
            self.kodi_starts()
        self.assertEqual(self.questions, [("addon#30361", "addon#30362")] * 3)

    def test_set_up_answer_opens_the_whole_setup(self):
        self.answers = [True]
        self.start(provider="")
        self.run_for(35)
        self.assertIn("RunScript(weather.ha,setup)", xbmc.BUILTINS)

    def test_set_up_elsewhere_is_none_of_its_business(self):
        self.start(provider="weather.someother", **self.ok_settings(ha_key="no-longer-valid"))
        self.run_for(60 * 60)
        self.assertEqual((self.questions, xbmcgui.NOTIFICATIONS, self.ha.hits), ([], [], []))

    def test_home_assistant_somewhere_else_after_a_long_outage(self):
        self.network = [self.ha.url]
        self.start(**self.ok_settings(ha_server=DEAD))
        self.run_for(8 * 60)
        self.assertEqual(self.questions, [], "HA may just be restarting")
        self.run_for(30 * 60)
        self.assertEqual(self.asked(), ["addon#30369"])
        self.assertEqual(xbmcgui.NOTIFICATIONS, [])


class TestTellingWithoutNagging(ServiceTestCase):
    def test_switched_off_home_assistant_is_mentioned_once_after_a_while(self):
        self.start(**self.ok_settings(ha_server=DEAD))
        self.run_for(8 * 60)
        self.assertEqual(xbmcgui.NOTIFICATIONS, [], "a restart for an update isn't worth a word")
        self.run_for(3 * 60 * 60)
        self.assertEqual(xbmcgui.NOTIFICATIONS, ["addon#30021"])
        self.assertEqual(self.questions, [])

    def test_looks_less_often_the_longer_it_lasts(self):
        self.start(**self.ok_settings(ha_server=DEAD))
        checks = []
        real_check = self.service.check
        self.service.check = lambda now: (checks.append(now), real_check(now))
        self.run_for(3 * 60 * 60)
        gaps = [b - a for a, b in zip(checks, checks[1:])]
        self.assertEqual(gaps[:4], [180, 360, 720, 1440])
        self.assertEqual(max(gaps), 30 * 60)

    def test_back_to_normal_after_it_works_again(self):
        self.start(**self.ok_settings(ha_key="no-longer-valid"))
        self.run_for(5 * 60)
        self.settings["ha_key"] = self.ha.token
        self.run_for(30 * 60)
        self.assertIsNone(self.service.question)
        self.assertEqual(self.service.recheck, self.service.RECHECK_FIRST)


class TestWhatStartsACheck(ServiceTestCase):
    def checks_after(self, action, seconds=10):
        hits = len(self.ha.hits)
        action()
        self.run_for(seconds)
        return len(self.ha.hits) > hits

    def test_a_failed_weather_update(self):
        self.start(**self.ok_settings())
        self.run_for(35)
        self.assertTrue(self.checks_after(lambda: xbmcgui.Window(HOME_WINDOW).setProperty(
            "weather.ha.update_problem", str(time.time()))))

    def test_settings_saved_by_the_user(self):
        self.start(**self.ok_settings())
        self.run_for(35)
        self.assertTrue(self.checks_after(self.service.settings_changed))

    def test_setup_closing(self):
        self.start(**self.ok_settings())
        self.run_for(35)
        home = xbmcgui.Window(HOME_WINDOW)
        home.setProperty("weather.ha.setup_open", str(time.time()))
        self.assertFalse(self.checks_after(self.service.settings_changed), "setup saves as it goes")
        self.assertTrue(self.checks_after(lambda: home.clearProperty("weather.ha.setup_open")))

    def test_not_while_a_settings_dialog_is_open(self):
        self.start(**self.ok_settings(ha_weather_forecast_entity_id="weather.old_name"))
        xbmc.STATE["conditions"].add("Window.IsActive(addonsettings)")
        self.run_for(10 * 60)
        self.assertEqual(self.ha.hits, [])
        xbmc.STATE["conditions"].discard("Window.IsActive(addonsettings)")
        self.run_for(5)
        self.assertEqual(self.settings["ha_weather_forecast_entity_id"], "weather.forecast_home")

    def test_nothing_new(self):
        self.start(**self.ok_settings())
        self.run_for(35)
        self.assertFalse(self.checks_after(lambda: None, seconds=60 * 60))


class TestWhichQuestion(ServiceTestCase):
    def question(self, finding, confirmed=True, lasted=0, entities=(), **settings):
        from plugin._service import WeatherService
        self.start(**settings)
        result = Diagnosis(finding=finding, url=DEAD, entity_id="weather.home", weather_entities=list(entities))
        return WeatherService(clock=self.clock, ask=self.fake_ask).question_for(result, confirmed, lasted)

    def test_certificate(self):
        self.assertEqual(self.question(Finding.CERTIFICATE), 30368)
        self.assertEqual(self.question(Finding.CERTIFICATE, ha_cert_pin="ab" * 32), 30367)

    def test_typo_in_the_address_needs_no_second_look(self):
        self.assertEqual(self.question(Finding.BAD_URL, confirmed=False), 30370)
        self.assertIsNone(self.question(Finding.TOKEN_REJECTED, confirmed=False))

    def test_weather_broken_in_home_assistant(self):
        broken = WeatherEntity("weather.home", "Home", "unavailable", True, True)
        working = WeatherEntity("weather.other", "Other", "sunny", True, True)
        self.assertIsNone(self.question(Finding.ENTITY_UNAVAILABLE, lasted=60, entities=[broken, working]))
        self.assertIsNone(self.question(Finding.ENTITY_UNAVAILABLE, lasted=4 * 3600, entities=[broken]))
        self.assertEqual(self.question(Finding.ENTITY_UNAVAILABLE, lasted=4 * 3600, entities=[broken, working]), 30372)

    def test_nothing_to_ask_about(self):
        for finding in (Finding.NO_WEATHER_ENTITIES, Finding.NOT_ONBOARDED, Finding.UNKNOWN):
            self.assertIsNone(self.question(finding, lasted=24 * 3600))


class TestWeatherUpdateAndService(ServiceTestCase):
    def test_update_leaves_problems_to_a_running_service(self):
        xbmcgui.reset()
        xbmcgui.Window(HOME_WINDOW).setProperty("weather.ha.service_alive", str(time.time()))
        result = run_plugin(same_session=True, **self.ok_settings(ha_key="no-longer-valid"))
        self.assertIsNone(result.error, result.error)
        self.assertEqual(result.notifications, [])
        self.assertTrue(xbmcgui.Window(HOME_WINDOW).getProperty("weather.ha.update_problem"))

    def test_without_the_service_the_update_still_says_it(self):
        result = run_plugin(**self.ok_settings(ha_key="no-longer-valid"))
        self.assertEqual(result.notifications, ["addon#30011"])


class TestServiceLoop(ServiceTestCase):
    def test_survives_its_own_bugs_and_reports_each_once(self):
        from plugin import _service
        self.start(**self.ok_settings())
        xbmc.STATE["abort_after"] = 5
        def buggy_tick(service):
            raise KeyError("boom")
        with mock.patch.object(_service.WeatherService, "tick", buggy_tick):
            _service.run_service(tick_seconds=0)
        reports = [m for _, m in xbmc.LOG if "Unexpected problem in the weather service" in m]
        self.assertEqual(len(reports), 1)
        self.assertEqual(xbmcgui.Window(HOME_WINDOW).getProperty("weather.ha.service_alive"), "")

    def test_kodi_calls_it_when_settings_change(self):
        from plugin import _service
        self.start(**self.ok_settings())
        service = _service.WeatherService(clock=self.clock, ask=self.fake_ask)
        _service._Monitor(service).onSettingsChanged()
        self.assertIsNotNone(service.settings_changed_at)

    def test_service_entry_point(self):
        import os
        import runpy
        self.start(**self.ok_settings())
        xbmc.STATE["abort_after"] = 2
        runpy.run_path(os.path.join(os.path.dirname(os.path.dirname(__file__)), "service.py"), run_name="__main__")
        self.assertFalse([m for level, m in xbmc.LOG if level == xbmc.LOGERROR])


class TestTheQuestionDialog(unittest.TestCase):
    def setUp(self):
        xbmc.reset()
        xbmcgui.reset()

    def ask(self):
        from plugin._prompt import ask
        return ask("Weather", "Fix it?", "Fix it", "Not now")

    def test_kodi_20_is_told_the_fix_is_the_default(self):
        xbmcgui.ANSWERS.append(("yesno", True))
        self.assertTrue(self.ask())
        self.assertEqual(xbmcgui.YESNO_OPTIONS[0]["defaultbutton"], xbmcgui.DLG_YESNO_YES_BTN)

    def test_kodi_19_gets_the_focus_moved_there(self):
        def kodi_19_yesno(dialog, heading, message, nolabel="", yeslabel="", autoclose=0):
            xbmc.STATE["conditions"] = {"Window.IsActive(yesnodialog)"}
            time.sleep(1.2)
            return False
        with mock.patch.object(xbmcgui.Dialog, "yesno", kodi_19_yesno):
            self.assertFalse(self.ask())
        self.assertIn("SetFocus(11)", xbmc.BUILTINS)

    def test_playback_starting_closes_it_unanswered(self):
        def started_playing(prompt):
            xbmc.STATE["conditions"] = {"Player.HasMedia"}
            time.sleep(1.2)
            return False
        xbmcgui.ANSWERS.append(("yesno", started_playing))
        self.assertIsNone(self.ask())
        self.assertIn("Dialog.Close(yesnodialog,true)", xbmc.BUILTINS)


class TestFixEntryPoint(ServiceTestCase):
    def test_goes_straight_to_the_repair(self):
        result = run_plugin(argv=("setup", "fix"), before_run=lambda: xbmcgui.ANSWERS.extend(
            [("select", 1), ("input", self.ha.token)]), **self.ok_settings(ha_key="no-longer-valid"))
        self.assertIsNone(result.error, result.error)
        self.assertEqual(xbmcaddon.SETTINGS["ha_key"], self.ha.token)
        self.assertNotIn("addon#30317", [a[1] for a in xbmcgui.ASKED], "no 'what to change' menu")

    def test_already_fine_again_just_says_so(self):
        result = run_plugin(argv=("setup", "fix"), **self.ok_settings())
        self.assertIsNone(result.error, result.error)
        self.assertEqual(result.notifications, ["addon#30327"])


if __name__ == "__main__":
    unittest.main()
