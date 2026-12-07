"""Minimal stand-in for Kodi's xbmcgui module."""
import collections
import threading

NOTIFICATION_INFO, NOTIFICATION_WARNING, NOTIFICATION_ERROR = "info", "warning", "error"
INPUT_ALPHANUM, ALPHANUM_HIDE_INPUT = 0, 2
DLG_YESNO_NO_BTN, DLG_YESNO_YES_BTN = 10, 11

WINDOWS = {}
NOTIFICATIONS = []
# Scripted user: a test queues (method, answer) pairs; every dialog call takes the next one and
# must be the method the test expected. An answer may be a function (called with the prompt).
ANSWERS = collections.deque()
ASKED = []                  # (method, heading/text) of every question, in order
MODAL_HOOK = []             # [function(window)] run in a thread when a WindowDialog goes modal
YESNO_OPTIONS = []          # labels / default button of every yes-no question


def reset():
    WINDOWS.clear()
    del NOTIFICATIONS[:]
    ANSWERS.clear()
    del ASKED[:]
    del YESNO_OPTIONS[:]
    del MODAL_HOOK[:]


def _answer(method, prompt, *extra):
    ASKED.append((method, prompt) + extra)
    if not ANSWERS:
        raise AssertionError("unexpected %s(%r) - no scripted answer left" % (method, prompt))
    expected, answer = ANSWERS.popleft()
    if expected != method:
        raise AssertionError("expected a %s, got %s(%r)" % (expected, method, prompt))
    return answer(prompt, *extra) if callable(answer) else answer


class Window:
    def __init__(self, existingWindowId=-1):
        self._props = WINDOWS.setdefault(existingWindowId, {})

    def setProperty(self, key, value):
        if not isinstance(key, str) or not isinstance(value, str):   # real Kodi raises here too
            raise TypeError("setProperty(%r, %r): key and value must be str" % (key, value))
        self._props[key] = value

    def getProperty(self, key):
        return self._props.get(key, "")

    def clearProperty(self, key):
        self._props.pop(key, None)


class Dialog:
    def notification(self, heading, message, icon=NOTIFICATION_INFO, time=5000, sound=True):
        if not isinstance(heading, str) or not isinstance(message, str):
            raise TypeError("notification(): heading and message must be str")
        NOTIFICATIONS.append(message)

    def ok(self, heading, message):
        ASKED.append(("ok", message))       # nothing to answer, just remembered for the test
        return True

    def yesno(self, heading, message, nolabel="", yeslabel="", autoclose=0, defaultbutton=DLG_YESNO_NO_BTN):
        YESNO_OPTIONS.append({"nolabel": nolabel, "yeslabel": yeslabel, "defaultbutton": defaultbutton})
        return _answer("yesno", message)

    def multiselect(self, heading, options, autoclose=0, preselect=None, useDetails=False):
        if preselect:
            raise AssertionError("nothing may be preselected")
        return _answer("multiselect", heading, list(options))

    def select(self, heading, items, *args, **kwargs):
        return _answer("select", heading, list(items))

    def input(self, heading, defaultt="", type=INPUT_ALPHANUM, option=0, autoclose=0):
        return _answer("input", heading, defaultt)

    def browseSingle(self, type, heading, shares, mask="", useThumbs=False, treatAsFolder=False, defaultt=""):
        return _answer("browseSingle", heading)


class DialogProgress:
    def create(self, heading, message=""):
        pass

    def update(self, percent, message=""):
        pass

    def iscanceled(self):
        return False

    def close(self):
        pass


class Action:
    def __init__(self, action_id):
        self._id = action_id

    def getId(self):
        return self._id


class _Control:
    def __init__(self, *args, **kwargs):
        self.args, self.kwargs, self.text = args, kwargs, None

    def setText(self, text):
        self.text = text


class ControlImage(_Control):
    pass


class ControlLabel(_Control):
    @property
    def label(self):
        return self.args[4]


class ControlTextBox(_Control):
    pass


class WindowDialog:
    def __init__(self):
        self.controls = []
        self._closed = threading.Event()

    def addControl(self, control):
        self.controls.append(control)

    def doModal(self):
        self._closed.clear()
        for hook in MODAL_HOOK:
            threading.Thread(target=hook, args=(self,), daemon=True).start()
        if not self._closed.wait(60):
            raise AssertionError("dialog never closed")

    def close(self):
        self._closed.set()

    def onAction(self, action):
        pass
