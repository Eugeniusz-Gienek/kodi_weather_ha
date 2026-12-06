"""Try the setup engine against a REAL Home Assistant, no Kodi needed. Run from the repo root:

    python3 test/manual_check.py discover [--debug]
    python3 test/manual_check.py doctor  http://192.168.1.10:8123 [entity_id]   (token from $HA_TOKEN)
    python3 test/manual_check.py login   http://192.168.1.10:8123 [--port 8099]

Add --insecure to skip certificate checks. Better, for your own CA: REQUESTS_CA_BUNDLE=/path/ca.pem

`login` prints an address to open on your phone (same Wi-Fi). It never prints the token itself;
the test token shows up in HA under Profile -> Security -> Long-lived access tokens, delete it there
afterwards if you don't want to keep it.
"""
import os
import platform
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lib.homeassistant import (  # noqa: E402
    PhoneLogin, clean_server_url, diagnose, find_home_assistants, local_ip_towards, unique_token_name
)


CHECK_SSL = "--insecure" not in sys.argv
ARGS = [a for a in sys.argv[1:] if a != "--insecure"]


def discover(debug=False):
    print("Looking for Home Assistant on the network (a few seconds)...")
    trace = []
    found = find_home_assistants(trace=trace, check_ssl=CHECK_SSL)
    if debug:
        print("\n".join("  . " + line for line in trace))
    for f in found:
        print("  %-35s name=%r version=%s uuid=%s %s" % (f.url, f.name, f.version, f.uuid or "-",
                                                         "" if f.finding == "ok" else "(%s)" % f.finding))
    if not found:
        print("  nothing found")


def doctor(url, entity_id="weather.forecast_home"):
    d = diagnose(url, os.environ.get("HA_TOKEN", ""), entity_id, check_ssl=CHECK_SSL)
    print("finding: %s  %s" % (d.finding, d.detail))
    if d.url_changed:
        print("works as %s (not %s)" % (d.url, d.url_given))
    print("HA %s, location %r" % (d.ha_version or "?", d.location_name))
    for e in d.weather_entities:
        print("  %-35s %-25r state=%s hourly=%s daily=%s" % (e.entity_id, e.name, e.state, e.hourly, e.daily))
    if d.suggested_entity:
        print("suggested: %s" % d.suggested_entity.entity_id)


def login(url, port=0):
    url = clean_server_url(url)
    local_ip = local_ip_towards(urllib.parse.urlsplit(url).hostname)
    session = PhoneLogin(url, local_ip, unique_token_name(platform.node() + " test"), port=port, check_ssl=CHECK_SSL)
    print("Open this on your phone (same Wi-Fi):\n\n    %s\n" % session.start())
    print("Waiting up to 10 minutes, Ctrl+C to give up...")
    try:
        outcome = session.wait()
    except KeyboardInterrupt:
        session.close()
        print("\ncancelled")
        return
    if outcome.ok:
        print("OK - created and verified a long-lived token called %r" % outcome.token_name)
    else:
        print("FAILED: %s (%s)" % (outcome.error, outcome.detail))


if __name__ == "__main__":
    args = ARGS
    if args[:1] == ["discover"]:
        discover(debug="--debug" in args)
    elif args[:1] == ["doctor"] and len(args) >= 2:
        doctor(*args[1:3])
    elif args[:1] == ["login"] and len(args) >= 2:
        login(args[1], int(args[args.index("--port") + 1]) if "--port" in args else 0)
    else:
        print(__doc__)
