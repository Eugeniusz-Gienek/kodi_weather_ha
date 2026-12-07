"""Minimal stand-in for Kodi's xbmcaddon module."""
import os
import tempfile

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SETTINGS = {}
INFO = {}


def reset(**settings):
    SETTINGS.clear()
    SETTINGS.update({
        "loc_title": "Home Assistant", "useHALocName": "false",
        "ha_server": "", "ha_key": "",
        "ha_weather_forecast_entity_id": "weather.forecast_home", "ha_sun_entity_id": "sun.sun",
        "ha_check_ssl": "true", "logEnabled": "true", "remove_seconds": "false",
        "errNotInform": "false", "ha_request_attempts": "1", "ha_fix_by_itself": "true",
    })
    SETTINGS.update({k: v for k, v in settings.items()})
    INFO.clear()
    INFO.update({
        "id": "weather.ha", "name": "Home Assistant Weather", "path": _REPO,
        "profile": tempfile.mkdtemp(prefix="weather.ha-profile-"),
    })


def _as_bool(v):
    return str(v).lower() == "true"


class Addon:
    def __init__(self, id=None):
        pass

    def getAddonInfo(self, id):
        return INFO[id]

    def getSetting(self, id):
        return str(SETTINGS.get(id, ""))

    def getSettingString(self, id):
        return str(SETTINGS.get(id, ""))

    def getSettingBool(self, id):
        return _as_bool(SETTINGS.get(id, "false"))

    def getSettingInt(self, id):
        return int(SETTINGS.get(id, 0) or 0)

    def getSettingNumber(self, id):
        return float(SETTINGS.get(id, 0) or 0)

    def setSetting(self, id, value):
        SETTINGS[id] = str(value)

    def setSettingString(self, id, value):
        SETTINGS[id] = str(value)

    def setSettingBool(self, id, value):
        SETTINGS[id] = "true" if value else "false"

    def setSettingInt(self, id, value):
        SETTINGS[id] = str(int(value))

    def getLocalizedString(self, id):
        return "addon#%d" % id if 30000 <= id < 31000 else ""


reset()
