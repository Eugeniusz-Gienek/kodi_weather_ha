"""Runs the add-on end to end against fake Kodi modules and a fake Home Assistant.

Usage from a test:  result = run_plugin(ha, ha_server=ha.url, ha_key=ha.token)
"""
import os
import runpy
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(HERE, "fakes"))
if REPO not in sys.path:
    sys.path.insert(1, REPO)

import xbmc       # noqa: E402  (fakes)
import xbmcaddon  # noqa: E402
import xbmcgui    # noqa: E402

WEATHER_WINDOW_ID = 12600


class Result:
    def __init__(self, error):
        self.error = error                       # traceback text if anything escaped, else None
        self.props = dict(xbmcgui.WINDOWS.get(WEATHER_WINDOW_ID, {}))
        self.notifications = list(xbmcgui.NOTIFICATIONS)
        self.log = list(xbmc.LOG)

    def logged(self, text):
        return any(text in msg for _, msg in self.log)


def run_plugin(keep_profile=False, playing_video=False, argv=("1",), **settings):
    profile = xbmcaddon.INFO.get("profile")
    window = dict(xbmcgui.WINDOWS.get(WEATHER_WINDOW_ID, {}))
    xbmc.reset()
    xbmcgui.reset()
    xbmcaddon.reset(**settings)
    if keep_profile:
        xbmcaddon.INFO["profile"] = profile
        xbmcgui.WINDOWS[WEATHER_WINDOW_ID] = window   # Kodi keeps window properties between runs
    xbmc.STATE["playing_video"] = playing_video
    sys.argv = [os.path.join(REPO, "default.py")] + list(argv)
    error = None
    try:
        runpy.run_path(os.path.join(REPO, "default.py"), run_name="__main__")
    except BaseException:
        error = traceback.format_exc()
    return Result(error)
