import traceback

import xbmc

if __name__ == '__main__':
    try:
        from plugin import KodiHomeAssistantWeatherPlugin
        KodiHomeAssistantWeatherPlugin()
    except Exception:
        # Last line of defence (e.g. a missing dependency): log it, but never show Kodi's script error dialog
        xbmc.log("[weather.ha] Unexpected problem, please report it with this log:\n" + traceback.format_exc(),
                 xbmc.LOGERROR)
