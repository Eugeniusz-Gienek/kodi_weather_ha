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
    STATE.update({"playing_video": False})


def log(msg, level=LOGDEBUG):
    LOG.append((level, msg))


def getRegion(id):
    return REGION[id]


def getLocalizedString(id):
    return "kodi#%d" % id


def executebuiltin(function, wait=False):
    BUILTINS.append(function)


def getCondVisibility(condition):
    return False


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
    def abortRequested(self):
        return False

    def waitForAbort(self, timeout=None):
        WAITS.append(timeout)   # recorded instead of slept, so tests stay fast
        return False


reset()
