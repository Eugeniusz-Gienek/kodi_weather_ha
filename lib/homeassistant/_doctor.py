"""Finds out, step by step, what (if anything) stands between Kodi and the weather.

Always ends with exactly ONE answer, so the user is told one thing to fix - never a wall of text.
Used by the "test connection" button, the setup wizard and the self-repair logic.
"""
from dataclasses import dataclass, field
from typing import List, Optional

import requests

from ._errors import RequestErrorCode, code_for_exception
from ._forecast import HomeAssistantWeatherCondition
from ._input import clean_entity_id, clean_server_url, clean_token

FORECAST_DAILY = 1
FORECAST_HOURLY = 2
_TIMEOUT = (5, 15)


class Finding:
    """The one answer. In order of the checks."""
    BAD_URL = "bad_url"                         # the address can't be used at all
    UNREACHABLE = "unreachable"                 # nobody answers there
    CERTIFICATE = "certificate"                 # https certificate can't be verified
    NOT_HOME_ASSISTANT = "not_home_assistant"   # something answers, but it isn't HA
    NOT_ONBOARDED = "not_onboarded"             # HA is there, but was never set up
    NO_TOKEN = "no_token"                       # HA found, we just aren't logged in yet
    TOKEN_REJECTED = "token_rejected"           # HA says no to our token
    NO_WEATHER_ENTITIES = "no_weather"          # HA has no weather integration at all
    ENTITY_MISSING = "entity_missing"           # our entity isn't there (renamed, removed, typo)
    ENTITY_UNAVAILABLE = "entity_unavailable"   # there, but the integration is down right now
    UNKNOWN = "unknown"                         # something we didn't foresee - details in the log
    OK = "ok"


@dataclass
class WeatherEntity:
    entity_id: str
    name: str
    state: Optional[str]
    hourly: bool
    daily: bool

    @property
    def available(self) -> bool:
        return HomeAssistantWeatherCondition.parse(self.state) is not None


@dataclass
class Diagnosis:
    finding: str
    detail: str = ""                    # for the log only, never shown as the main message
    url: str = ""                       # cleaned address that was checked
    entity_id: str = ""                 # cleaned entity id that was checked
    ha_version: str = ""
    location_name: str = ""
    weather_entities: List[WeatherEntity] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.finding == Finding.OK

    @property
    def suggested_entity(self) -> Optional[WeatherEntity]:
        """The entity to use without asking: the only one there is, or the only one that works."""
        if len(self.weather_entities) == 1:
            return self.weather_entities[0]
        working = [e for e in self.weather_entities if e.available]
        return working[0] if len(working) == 1 else None


class _Stop(Exception):
    def __init__(self, finding: str, detail: str = ""):
        super().__init__(detail)
        self.finding, self.detail = finding, detail


def _finding_for_code(code: int) -> str:
    return {
        RequestErrorCode.SSL: Finding.CERTIFICATE,
        RequestErrorCode.BAD_URL: Finding.BAD_URL,
    }.get(code, Finding.UNREACHABLE)


def _get(url: str, token: Optional[str], check_ssl: bool) -> requests.Response:
    headers = {"Authorization": "Bearer " + token} if token else {}
    try:
        return requests.get(url, headers=headers, verify=check_ssl, timeout=_TIMEOUT)
    except requests.exceptions.RequestException as e:
        raise _Stop(_finding_for_code(code_for_exception(e)), str(e))
    except ValueError as e:
        raise _Stop(Finding.BAD_URL, str(e))


def _json(response: requests.Response):
    try:
        return response.json()
    except ValueError:
        return None


def is_home_assistant(url: str, check_ssl: bool = True) -> str:
    """Asks the one page HA serves to anybody (the login providers). Returns a Finding:
    OK (it's HA), NOT_ONBOARDED, NOT_HOME_ASSISTANT, UNREACHABLE, CERTIFICATE or BAD_URL."""
    try:
        r = _get(url + "/auth/providers", None, check_ssl)
    except _Stop as stop:
        return stop.finding
    data = _json(r)
    if r.status_code == 400 and isinstance(data, dict) and data.get("code") == "onboarding_required":
        return Finding.NOT_ONBOARDED
    if r.ok and (isinstance(data, list) or (isinstance(data, dict) and "providers" in data)):
        return Finding.OK       # a list is what HA versions before 2023 sent
    return Finding.NOT_HOME_ASSISTANT


def list_weather_entities(url: str, token: str, check_ssl: bool = True) -> List[WeatherEntity]:
    r = _get(url + "/api/states", token, check_ssl)
    if r.status_code in (401, 403):
        raise _Stop(Finding.TOKEN_REJECTED, "HTTP %d on /api/states" % r.status_code)
    states = _json(r)
    if not r.ok or not isinstance(states, list):
        raise _Stop(Finding.NOT_HOME_ASSISTANT, "HTTP %d on /api/states" % r.status_code)
    entities = []
    for state in states:
        entity_id = state.get("entity_id") if isinstance(state, dict) else None
        if not isinstance(entity_id, str) or not entity_id.startswith("weather."):
            continue
        attributes = state.get("attributes") if isinstance(state.get("attributes"), dict) else {}
        try:
            features = int(attributes.get("supported_features") or 0)
        except (TypeError, ValueError):
            features = 0
        name = attributes.get("friendly_name")
        entities.append(WeatherEntity(
            entity_id=entity_id,
            name=name if isinstance(name, str) and name.strip() else entity_id,
            state=state.get("state") if isinstance(state.get("state"), str) else None,
            hourly=bool(features & FORECAST_HOURLY),
            daily=bool(features & FORECAST_DAILY),
        ))
    return sorted(entities, key=lambda e: (not e.available, e.name.lower()))


def diagnose(raw_url: str, raw_token: str, raw_entity_id: str, check_ssl: bool = True) -> Diagnosis:
    """Runs the checks in order and stops at the first problem. Never raises."""
    url = clean_server_url(raw_url)
    token = clean_token(raw_token)
    entity_id = clean_entity_id(raw_entity_id, domain="weather")
    result = Diagnosis(finding=Finding.OK, url=url, entity_id=entity_id)
    try:
        if not url:
            raise _Stop(Finding.BAD_URL, "address %r can't be used" % (raw_url or ""))
        found = is_home_assistant(url, check_ssl)
        if found != Finding.OK:
            raise _Stop(found, url)
        if not token:
            raise _Stop(Finding.NO_TOKEN)

        r = _get(url + "/api/config", token, check_ssl)
        if r.status_code in (401, 403):
            raise _Stop(Finding.TOKEN_REJECTED, "HTTP %d on /api/config" % r.status_code)
        config = _json(r)
        if isinstance(config, dict):
            result.ha_version = str(config.get("version") or "")
            result.location_name = str(config.get("location_name") or "")

        result.weather_entities = list_weather_entities(url, token, check_ssl)
        if not result.weather_entities:
            raise _Stop(Finding.NO_WEATHER_ENTITIES)
        entity = next((e for e in result.weather_entities if e.entity_id == entity_id), None)
        if entity is None:
            raise _Stop(Finding.ENTITY_MISSING, "no %r" % entity_id)
        if not entity.available:
            raise _Stop(Finding.ENTITY_UNAVAILABLE, "%s is %r" % (entity_id, entity.state))
    except _Stop as stop:
        result.finding, result.detail = stop.finding, stop.detail
    except Exception as e:      # a doctor that crashes is worse than no doctor
        result.finding, result.detail = Finding.UNKNOWN, "unexpected: %r" % e
    return result
