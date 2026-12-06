"""Minimal stand-in for Kodi's xbmcgui module."""
NOTIFICATION_INFO, NOTIFICATION_WARNING, NOTIFICATION_ERROR = "info", "warning", "error"

WINDOWS = {}
NOTIFICATIONS = []


def reset():
    WINDOWS.clear()
    del NOTIFICATIONS[:]


class Window:
    def __init__(self, existingWindowId=-1):
        self._props = WINDOWS.setdefault(existingWindowId, {})

    def setProperty(self, key, value):
        self._props[key] = value

    def getProperty(self, key):
        return self._props.get(key, "")

    def clearProperty(self, key):
        self._props.pop(key, None)


class Dialog:
    def notification(self, heading, message, icon=NOTIFICATION_INFO, time=5000, sound=True):
        NOTIFICATIONS.append(message)
