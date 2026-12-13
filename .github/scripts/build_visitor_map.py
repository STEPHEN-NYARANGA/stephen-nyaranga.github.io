"""Turn GA4 and GoatCounter statistics into the public visitor-map file.

Usage: python build_visitor_map.py <report.json> <realtime.json> <goatcounter.json> <previous.json> <output.json> <start-date>

report.json is a runReport from <start-date> (YYYY-MM-DD, when counting began) to today
(processed data, which can lag by up to a day or two); realtime.json is a
runRealtimeReport for the last 30 minutes. Both are active users by country. Realtime
visitors are inside the report window, so each country gets the larger of the two counts
(a lower bound; nothing is added twice).
goatcounter.json is GoatCounter's locations report. It is used only for EU/EEA countries,
the UK and Switzerland, where GA4 leaves out visitors who have not accepted cookies. It
counts visits, not users, so those rows carry "unit": "visits". The two sources are never
added together: the larger count is used.
previous.json is the file currently published on the site. If it has the same start date,
its countries are carried forward, again taking the larger count, so a country stays on the
record even if Google Analytics later drops old data. Changing the start date resets the record.
Only country code, name, centre point and count are written. Counts below MIN_COUNT
are replaced by null so small numbers are not exposed. If the report is missing or is an
error, the previous file is published again unchanged; if there is none, status is
"unavailable" so the homepage can say so.
"""
import json
import os
import sys
from datetime import date, datetime, timedelta, timezone

MIN_COUNT = 5
# Same list as CONSENT_REGIONS in analytics.js: analytics cookies are off by default here.
CONSENT_REGIONS = set(
    "AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE IS LI NO GB CH".split())
PROPERTY_TZ = timezone(timedelta(hours=2))  # GA4 property reporting time zone (Rwanda)
# Approximate country centre points, from Google's DSPL canonical countries table.
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "country_centroids.json"), encoding="utf8") as _f:
    CENTROIDS = json.load(_f)
# Country bounding boxes [west, south, east, north], public domain (sandstrom/country-bounding-boxes,
# derived from Natural Earth). Used only to frame the map; countries missing here get a box
# around their centre point.
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "country_bounds.json"), encoding="utf8") as _f:
    BOUNDS = json.load(_f)


def read_rows(path):
    """Return {code: (name, users)} from a report file; raises if missing or an error."""
    with open(path, encoding="utf8") as f:
        report = json.load(f)
    if "error" in report:
        raise ValueError("API error %s" % report["error"].get("code"))
    rows = {}
    for row in report.get("rows", []):
        code, name = (d["value"] for d in row["dimensionValues"])
        users = int(row["metricValues"][0]["value"])
        code = code.upper()
        if code in CENTROIDS and users > 0:  # skips "(not set)" and unknown codes
            rows[code] = (name, users)
    return rows


def read_goatcounter(path):
    """Return {code: (name, visits)} for the consent regions; raises if missing or an error."""
    with open(path, encoding="utf8") as f:
        stats = json.load(f)["stats"]
    return {s["id"]: (s["name"], int(s["count"])) for s in stats
            if s.get("id") in CONSENT_REGIONS and s["id"] in CENTROIDS and int(s["count"]) > 0}


def read_previous(path):
    """Return the published file if it is usable, otherwise None."""
    try:
        with open(path, encoding="utf8") as f:
            prev = json.load(f)
        if prev["status"] != "ok":
            return None
        for c in prev["countries"]:
            if c["code"] not in CENTROIDS or not (c["users"] is None or isinstance(c["users"], int)):
                return None
        return prev
    except Exception as exc:
        print("previous file skipped: %s" % type(exc).__name__, file=sys.stderr)
        return None


def main(src, realtime_src, goatcounter_src, previous_src, dst, start):
    date.fromisoformat(start)  # fail the build on a malformed start date
    today = datetime.now(PROPERTY_TZ).date()
    out = {
        "status": "unavailable",
        "start_date": start,
        "end_date": today.isoformat(),
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "min_count": MIN_COUNT,
        "metric": "active users",
        "countries": [],
    }
    prev = read_previous(previous_src)
    merged = {}

    def keep(code, name, count, unit):
        if code not in merged or count > merged[code][1]:
            merged[code] = (merged[code][0] if code in merged else name, count, unit)

    try:
        report = read_rows(src)
        try:  # first, so that visits win a tie
            european = read_goatcounter(goatcounter_src)
            for code, (name, visits) in european.items():
                keep(code, name, visits, "visits")
            print("goatcounter=ok countries=%d" % len(european))
        except Exception as exc:
            print("goatcounter data skipped: %s" % type(exc).__name__, file=sys.stderr)
        for code, (name, users) in report.items():
            keep(code, name, users, "users")
        try:
            for code, (name, users) in read_rows(realtime_src).items():
                keep(code, name, users, "users")
        except Exception as exc:
            print("realtime data skipped: %s" % type(exc).__name__, file=sys.stderr)
        if prev and prev["start_date"] == start:
            for c in prev["countries"]:
                unit = "visits" if c.get("unit") == "visits" else "users"
                keep(c["code"], c["name"], c["users"] or 0, unit)  # null means fewer than MIN_COUNT
        for code, (name, users, unit) in sorted(merged.items(), key=lambda kv: -kv[1][1]):
            lat, lng = CENTROIDS[code]
            bbox = BOUNDS.get(code) or [lng - 2, lat - 2, lng + 2, lat + 2]
            out["countries"].append({
                "code": code,
                "name": name,
                "lat": lat,
                "lng": lng,
                "bbox": bbox,
                "users": users if users >= MIN_COUNT else None,
                "unit": unit,
            })
        out["status"] = "ok"
    except Exception as exc:  # report the failure without leaking the response
        print("report unavailable: %s" % type(exc).__name__, file=sys.stderr)
        if prev:  # keep the record rather than replacing it with an empty map
            out = prev
            out.pop("maps_key", None)
    # Restricted browser key for the Maps JavaScript API (a public, referrer-locked key, not a
    # secret); kept in a repository variable so it is never committed.
    if os.environ.get("GMAPS_BROWSER_KEY"):
        out["maps_key"] = os.environ["GMAPS_BROWSER_KEY"]
    with open(dst, "w", encoding="utf8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print("status=%s countries=%d" % (out["status"], len(out["countries"])))


if __name__ == "__main__":
    main(*sys.argv[1:7])
