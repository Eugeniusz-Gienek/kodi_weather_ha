"""Minimal stand-in for Kodi's xbmc module, enough to run the add-on outside Kodi."""

LOGDEBUG, LOGINFO, LOGWARNING, LOGERROR, LOGFATAL = 0, 1, 2, 3, 4

REGION = {}
LOG = []
BUILTINS = []
WAITS = []
STATE = {}


def reset():
    REGION.clear()
    REGION.update({
        "tempunit": "°C", "speedunit": "km/h", "time": "%H:%M:%S",
        "dateshort": "%d/%m/%Y", "datelong": "%A, %d %B %Y",
    })
    del LOG[:]
    del BUILTINS[:]
    del WAITS[:]
    STATE.clear()
    STATE.update({"playing_video": False, "conditions": set(), "abort_after": None})
    CORE_SETTINGS.clear()
    CORE_SETTINGS.update({"weather.addon": "weather.ha"})
    del SETTING_CHANGES[:]


def log(msg, level=LOGDEBUG):
    LOG.append((level, msg))


def getRegion(id):
    return REGION[id]


def getLocalizedString(id):
    return "kodi#%d" % id


def executebuiltin(function, wait=False):
    BUILTINS.append(function)


def getCondVisibility(condition):
    return condition in STATE["conditions"]     # tests list the ones that are true right now


CORE_SETTINGS = {}
SETTING_CHANGES = []        # (setting, value) for every change, in order


def executeJSONRPC(request):
    import json
    call = json.loads(request)
    params = call.get("params", {})
    if call["method"] == "Settings.GetSettingValue":
        return json.dumps({"id": 1, "jsonrpc": "2.0", "result": {"value": CORE_SETTINGS.get(params["setting"], "")}})
    if call["method"] == "Settings.SetSettingValue":
        if CORE_SETTINGS.get(params["setting"]) != params["value"]:
            SETTING_CHANGES.append((params["setting"], params["value"]))   # Kodi only reacts to real changes
        CORE_SETTINGS[params["setting"]] = params["value"]
        return json.dumps({"id": 1, "jsonrpc": "2.0", "result": True})
    return json.dumps({"id": 1, "jsonrpc": "2.0", "error": {"code": -32601, "message": "Method not found."}})


def getIPAddress():
    return STATE.get("ip", "127.0.0.1")


def getInfoLabel(label):
    return {"System.FriendlyName": "Kitchen"}.get(label, "")


class Player:
    def isPlayingVideo(self):
        return STATE["playing_video"]

    def isPlaying(self):
        return STATE["playing_video"]


class Monitor:
    def __init__(self):
        pass

    def abortRequested(self):
        return STATE["abort_after"] is not None and STATE["abort_after"] <= 0

    def waitForAbort(self, timeout=None):
        WAITS.append(timeout)   # recorded instead of slept, so tests stay fast
        if STATE["abort_after"] is not None:
            STATE["abort_after"] -= 1       # Kodi closes after this many waits
            return STATE["abort_after"] < 0
        return False

    def onSettingsChanged(self):
        pass


reset()
