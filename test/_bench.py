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


def new_python():
    """Kodi starts every script in a Python of its own, so nothing is remembered from the one before."""
    from plugin import _kodi_adapter
    _kodi_adapter._addresses_used.clear()
    _kodi_adapter._tokens_used.clear()


def run_plugin(keep_profile=False, same_session=False, playing_video=False, argv=("1",), before_run=None, **settings):
    """keep_profile: the add-on's data folder survives (like on a real device).
    same_session: Kodi wasn't restarted since the last run, so window properties are still there."""
    profile = xbmcaddon.INFO.get("profile")
    windows = {k: dict(v) for k, v in xbmcgui.WINDOWS.items()}
    xbmc.reset()
    xbmcgui.reset()
    xbmcaddon.reset(**settings)
    if keep_profile or same_session:
        xbmcaddon.INFO["profile"] = profile
    if same_session:
        xbmcgui.WINDOWS.update(windows)
    xbmc.STATE["playing_video"] = playing_video
    if before_run:
        before_run()        # e.g. queue the answers of a scripted user
    new_python()
    sys.argv = [os.path.join(REPO, "default.py")] + list(argv)
    error = None
    try:
        runpy.run_path(os.path.join(REPO, "default.py"), run_name="__main__")
    except BaseException:
        error = traceback.format_exc()
    return Result(error)
