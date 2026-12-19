#!/usr/bin/env python3
"""Compile TheBus + Skyline GTFS into thebus.scroll, an offline ScrollSet.

Usage:
  python3 tools/buildSchedule.py path/to/gtfs thebus.scroll

Get the GTFS feed from https://www.thebus.org/transitdata/production/google_transit.zip
and unzip it into a folder (the .txt files). Everything in the feed is kept:
routes, stops, shapes, stop patterns, trips with times, and the service calendar.
Shapes are simplified to about 10 meters; times stay at their published minute.
"""

import collections
import csv
import datetime
import math
import os
import sys

BASE36 = "0123456789abcdefghijklmnopqrstuvwxyz"
METERS_PER_DEG = 111320.0
R_EARTH = 6371000.0


def b36(n, width=2):
    assert 0 <= n < 36 ** width, n
    out = ""
    while n:
        out = BASE36[n % 36] + out
        n //= 36
    return out.rjust(width, "0")


def mins(hms):
    h, m, s = map(int, hms.split(":"))
    return h * 60 + m


def haversine(a, b):
    lat1, lon1 = math.radians(a[0]), math.radians(a[1])
    lat2, lon2 = math.radians(b[0]), math.radians(b[1])
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * R_EARTH * math.asin(min(1.0, math.sqrt(h)))


def perp_dist(p, a, b):
    ax, ay = a
    bx, by = b
    px, py = p
    dx, dy = bx - ax, by - ay
    if dx == 0 and dy == 0:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def rdp(points, eps):
    """Ramer-Douglas-Peucker, iterative so long shapes don't blow the stack."""
    n = len(points)
    if n < 3:
        return points[:]
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        if b <= a + 1:
            continue
        md, mi = 0.0, -1
        pa, pb = points[a], points[b]
        for i in range(a + 1, b):
            d = perp_dist(points[i], pa, pb)
            if d > md:
                md, mi = d, i
        if md > eps:
            keep[mi] = True
            stack.append((a, mi))
            stack.append((mi, b))
    return [p for p, k in zip(points, keep) if k]


def cum_dist(points):
    out = [0.0]
    for i in range(1, len(points)):
        out.append(out[-1] + haversine(points[i - 1], points[i]))
    return out


def project_stop(shape, shape_cum, lat, lon, start_seg):
    """Closest point on the shape from start_seg onward. Returns (meters, segment)."""
    best_d, best_seg, best_t = float("inf"), start_seg, 0.0
    coslat = math.cos(math.radians(lat))
    for i in range(start_seg, len(shape) - 1):
        a, b = shape[i], shape[i + 1]
        dx = (b[1] - a[1]) * coslat
        dy = b[0] - a[0]
        px = (lon - a[1]) * coslat
        py = lat - a[0]
        seg2 = dx * dx + dy * dy
        t = 0.0 if seg2 == 0 else max(0.0, min(1.0, (px * dx + py * dy) / seg2))
        ddx, ddy = px - t * dx, py - t * dy
        d2 = ddx * ddx + ddy * ddy
        if d2 < best_d:
            best_d, best_seg, best_t = d2, i, t
    seg_len = shape_cum[best_seg + 1] - shape_cum[best_seg]
    return shape_cum[best_seg] + seg_len * best_t, best_seg


STATIONS = [
    ("10047", "Kualakaʻi", "East Kapolei"),
    ("10046", "Keoneʻae", "UH–West Oʻahu"),
    ("10045", "Honouliuli", "Hoʻopili"),
    ("10044", "Hōʻaeʻae", "West Loch"),
    ("10043", "Pouhala", "Waipahu Transit Center"),
    ("10056", "Hālaulani", "Leeward Community College"),
    ("10053", "Waiawa", "Pearl Highlands"),
    ("10054", "Kalauao", "Pearlridge"),
    ("10055", "Hālawa", "Aloha Stadium"),
    ("10033", "Makalapa", "Joint Base Pearl Harbor–Hickam"),
    ("10032", "Lelepaua", "Daniel K. Inouye Airport"),
    ("10031", "Ahua", "Lagoon Drive"),
    ("10030", "Kahauiki", "Kalihi Transit Center"),
]


def main():
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(2)
    src, out_path = sys.argv[1], sys.argv[2]
    p = lambda name: os.path.join(src, name)

    def read(name):
        with open(p(name), newline="", encoding="latin-1") as f:
            return list(csv.DictReader(f))

    routes = read("routes.txt")
    stops = read("stops.txt")
    trips = read("trips.txt")
    calendar = read("calendar.txt")
    calendar_dates = read("calendar_dates.txt")
    feed_info = read("feed_info.txt")[0] if os.path.exists(p("feed_info.txt")) else {}
    agency = read("agency.txt")

    # Shapes -----------------------------------------------------------------
    raw_shapes = collections.defaultdict(list)
    with open(p("shapes.txt"), newline="", encoding="latin-1") as f:
        for r in csv.DictReader(f):
            raw_shapes[r["shape_id"]].append(
                (int(r["shape_pt_sequence"]), float(r["shape_pt_lat"]), float(r["shape_pt_lon"]))
            )
    shapes = {}
    for sid, pts in raw_shapes.items():
        pts = [(la, lo) for _, la, lo in sorted(pts)]
        eps = 0.00003 if sid.startswith("SKY") else 0.00012
        simp = rdp(pts, eps)
        # Round to 5 decimals (~1 m) after simplifying.
        shapes[sid] = [(round(la, 5), round(lo, 5)) for la, lo in simp]
    shape_cum = {sid: cum_dist(pts) for sid, pts in shapes.items()}

    # Stop times -------------------------------------------------------------
    trip_stops = collections.defaultdict(list)
    with open(p("stop_times.txt"), newline="", encoding="latin-1") as f:
        for r in csv.DictReader(f):
            trip_stops[r["trip_id"]].append(
                (int(r["stop_sequence"]), r["stop_id"], int(r["arrival_time"].split(":")[0]) * 60 + int(r["arrival_time"].split(":")[1]))
            )
    for tid in trip_stops:
        trip_stops[tid].sort()
        seq = [s for _, s, _ in trip_stops[tid]]
        if len(set(seq)) != len(seq):
            # A stop repeated inside one trip is legal but not present here; keep it safe.
            pass

    stop_by_id = {s["stop_id"]: s for s in stops}

    # Patterns ---------------------------------------------------------------
    # A pattern is route + direction + shape + the ordered stop list.
    pattern_map = {}
    pattern_trips = []
    trip_pattern = {}
    for t in trips:
        tid = t["trip_id"]
        st = trip_stops[tid]
        key = (t["route_id"], t["direction_id"], t["shape_id"], tuple(s for _, s, _ in st))
        idx = pattern_map.get(key)
        if idx is None:
            idx = len(pattern_trips)
            pattern_map[key] = idx
            pattern_trips.append({"key": key, "trips": [], "st": st})
        pattern_trips[idx]["trips"].append(t)
        trip_pattern[tid] = idx

    # Project each pattern's stops onto its shape (ordered, monotonic) --------
    used_stops = set()
    for pat in pattern_trips:
        route_id, direction, shape_id, stop_seq = pat["key"]
        used_stops.update(stop_seq)
        shape = shapes[shape_id]
        cum = shape_cum[shape_id]
        dists, seg = [], 0
        prev = 0.0
        for sid in stop_seq:
            s = stop_by_id[sid]
            lat, lon = float(s["stop_lat"]), float(s["stop_lon"])
            d, seg_hit = project_stop(shape, cum, lat, lon, seg)
            # keep the projection moving forward along the shape
            if seg_hit > seg:
                seg = seg_hit
            d = max(prev, min(d, cum[-1]))
            # Keep a stop at least 1 m ahead of the previous one when the route has room.
            if d < prev + 1 and prev + 1 <= cum[-1]:
                d = prev + 1
            dists.append(int(round(d)))
            prev = d
        pat["stops"] = stop_seq
        pat["dist"] = dists

    # Services ---------------------------------------------------------------
    svc = {}
    for r in calendar:
        svc[r["service_id"]] = {
            "days": "".join(r[d] for d in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")),
            "start": r["start_date"],
            "end": r["end_date"],
            "ex": {},
        }
    for r in calendar_dates:
        s = svc.setdefault(r["service_id"], {"days": "0000000", "start": "", "end": "", "ex": {}})
        s["ex"][r["date"]] = r["exception_type"]
    service_ids = sorted(svc, key=int)

    # Head signs -------------------------------------------------------------
    headsigns = []
    head_index = {}
    for t in trips:
        h = t["trip_headsign"].strip()
        if h not in head_index:
            head_index[h] = len(headsigns)
            headsigns.append(h)

    # Route order: buses first by short name length then natural, Skyline last? Keep file order for ids.
    route_rows = sorted(routes, key=lambda r: (r["agency_id"] == "Skyline", r["route_id"].zfill(4)))
    route_ids = {r["route_id"] for r in route_rows}

    # Output -----------------------------------------------------------------
    L = []
    add = L.append
    add("importOnly")
    add("")
    add("// TheBus + Skyline schedule for Oʻahu, as a ScrollSet.")
    add("// Generated by tools/buildSchedule.py from the official GTFS feed:")
    add("// " + (feed_info.get("feed_publisher_url") or "https://www.thebus.org") + "/transitdata/production/google_transit.zip")
    add("// Feed " + feed_info.get("feed_version", "") + " (" + feed_info.get("feed_start_date", "") + " to " + feed_info.get("feed_end_date", "") + ")")
    add("// Route and schedule data: Oahu Transit Services, Inc. / City and County of Honolulu.")
    add("// Do not edit by hand; re-run the generator to refresh the schedule.")
    add("")
    add("abstractRecordMeasureParser")
    add(" // Concept fields carry data for the build-time compiler; they do not render as page text.")
    add(" extends abstractStringMeasureParser")
    add(" javascript")
    add('  buildHtml() { return "" }')
    add("")
    add("idParser")
    add(" description Record identifier.")
    add(" extends abstractIdParser")
    add(" boolean isConceptDelimiter true")
    add(" boolean isMeasureRequired true")
    add(" javascript")
    add('  buildHtml() { return "" }')
    add("")
    for name, desc in [
        ("kind", "Record type: meta, service, route, stop, station, shape, pattern, headsign or trip."),
        ("version", "GTFS feed version."),
        ("startDate", "First service date in the feed."),
        ("endDate", "Last service date in the feed."),
        ("timezone", "Agency timezone."),
        ("source", "GTFS feed source URL."),
        ("publisher", "GTFS publisher."),
        ("days", "Seven flags, Monday through Sunday."),
        ("start", "Start date (YYYYMMDD) for this service."),
        ("end", "End date (YYYYMMDD) for this service."),
        ("exceptions", "Calendar date exceptions as YYYYMMDD:type tokens."),
        ("route", "Route identifier, matching routes.txt."),
        ("short", "Short name shown on the bus."),
        ("name", "Long name, or stop/station name."),
        ("stop", "Stop identifier, matching stops.txt."),
        ("sub", "Secondary station name."),
        ("order", "Station order from west to east."),
        ("type", "GTFS route type: 1 rail, 3 bus."),
        ("agency", "Agency: TheBus or Skyline."),
        ("color", "Route color."),
        ("text", "Route text color."),
        ("lat", "Latitude in degrees."),
        ("lon", "Longitude in degrees."),
        ("path", "Shape points as lat,lng pairs separated by spaces."),
        ("dir", "Direction id: 0 or 1."),
        ("shape", "Shape identifier."),
        ("stops", "Ordered stop identifiers."),
        ("dist", "Meters along the shape for each stop."),
        ("pattern", "Pattern index."),
        ("service", "Service identifier."),
        ("times", "Cumulative minutes from trip start at each stop, two base36 characters per stop."),
        ("block", "Vehicle block identifier."),
        ("head", "Index into the headsign list."),
    ]:
        add(name + "Parser")
        add(" description " + desc)
        add(" extends abstractRecordMeasureParser")
        add("")
    add("thebusDataParser")
    add(" cue thebusData")
    add(" description Compile the schedule ScrollSet to compressed JSON for the app.")
    add(" extends abstractScrollParser")
    add(" javascript")
    add('  buildHtml() {')
    add('   const zlib = require("zlib")')
    add('   const rows = this.root.concepts')
    add('   const pick = (c, keys) => keys.map(k => c[k] === undefined || c[k] === "" ? "" : c[k])')
    add('   const byKind = k => rows.filter(c => c.kind === k)')
    add('   const data = {')
    add('    meta: Object.fromEntries(Object.entries(byKind("meta")[0] || {}).filter(([,v]) => v !== "")),')
    add('    services: byKind("service").map(c => [c.service, c.days, c.start, c.end, c.exceptions ? c.exceptions.split(" ").map(x => x.split(":")) : []]),')
    add('    routes: byKind("route").map(c => pick(c, ["route", "short", "name", "type", "agency", "color", "text"])),')
    add('    stops: byKind("stop").map(c => [c.stop, c.name, Number(c.lat), Number(c.lon)]),')
    add('    stations: byKind("station").map(c => [c.stop, c.name, c.sub, Number(c.order)]),')
    add('    shapes: byKind("shape").map(c => [c.shape, c.path]),')
    add('    patterns: byKind("pattern").map(c => [Number(c.pattern), c.route, Number(c.dir), c.shape, c.stops, c.dist]),')
    add('    headsigns: byKind("headsign").map(c => c.name),')
    add('    trips: byKind("trip").map(c => [c.id, Number(c.pattern), c.service, Number(c.start), c.times, c.block, Number(c.head)]),')
    add('   }')
    add('   const b64 = zlib.gzipSync(Buffer.from(JSON.stringify(data)), { level: 9 }).toString("base64")')
    add('   return `<script id="thebus-data" type="application/octet-stream">${b64}</script>`')
    add('  }')
    add("")

    # meta
    add("id meta")
    add("kind meta")
    add("version " + feed_info.get("feed_version", ""))
    add("startDate " + feed_info.get("feed_start_date", ""))
    add("endDate " + feed_info.get("feed_end_date", ""))
    add("timezone " + (agency[0]["agency_timezone"] if agency else "Pacific/Honolulu"))
    add("source https://www.thebus.org/transitdata/production/google_transit.zip")
    add("publisher " + (feed_info.get("feed_publisher_name") or "TheBus"))
    add("")

    for sid in service_ids:
        s = svc[sid]
        ex = " ".join(f"{d}:{s['ex'][d]}" for d in sorted(s["ex"]))
        add("id s" + sid)
        add("kind service")
        add("service " + sid)
        add("days " + s["days"])
        add("start " + s["start"])
        add("end " + s["end"])
        if ex:
            add("exceptions " + ex)
        add("")

    for r in route_rows:
        add("id rt" + r["route_id"])
        add("kind route")
        add("route " + r["route_id"])
        short = (r["route_short_name"] or r["route_long_name"] or r["route_id"]).strip()
        add("short " + short)
        add("name " + r["route_long_name"].strip())
        add("type " + r["route_type"])
        add("agency " + r["agency_id"])
        if r["route_color"]:
            add("color " + r["route_color"])
        if r["route_text_color"]:
            add("text " + r["route_text_color"])
        add("")

    for sid in sorted(used_stops, key=lambda x: (not x.isdigit(), x.zfill(10) if x.isdigit() else x)):
        s = stop_by_id[sid]
        add("id st" + sid)
        add("kind stop")
        add("stop " + sid)
        add("name " + s["stop_name"].strip())
        add("lat " + f"{float(s['stop_lat']):.6f}")
        add("lon " + f"{float(s['stop_lon']):.6f}")
        add("")

    for i, (sid, name, sub) in enumerate(STATIONS, 1):
        add("id sta" + sid)
        add("kind station")
        add("stop " + sid)
        add("name " + name)
        add("sub " + sub)
        add("order " + str(i))
        add("")

    for sid in sorted(shapes, key=lambda x: (not x.isdigit(), x.zfill(10) if x.isdigit() else x)):
        pts = " ".join(f"{la:.5f},{lo:.5f}" for la, lo in shapes[sid])
        add("id sh" + sid)
        add("kind shape")
        add("shape " + sid)
        add("path " + pts)
        add("")

    for i, pat in enumerate(pattern_trips):
        route_id, direction, shape_id, stop_seq = pat["key"]
        add("id p" + str(i))
        add("kind pattern")
        add("pattern " + str(i))
        add("route " + route_id)
        add("dir " + direction)
        add("shape " + shape_id)
        add("stops " + " ".join(stop_seq))
        add("dist " + " ".join(str(d) for d in pat["dist"]))
        add("")

    for i, h in enumerate(headsigns):
        add("id h" + str(i))
        add("kind headsign")
        add("name " + h)
        add("")

    for i, pat in enumerate(pattern_trips):
        for t in sorted(pat["trips"], key=lambda x: (trip_stops[x["trip_id"]][0][2], x["trip_id"])):
            tid = t["trip_id"]
            st = trip_stops[tid]
            t0 = st[0][2]
            offsets = [s[2] - t0 for s in st]
            assert offsets[0] == 0 and all(0 <= o < 36 * 36 for o in offsets), (tid, offsets[-1])
            times = "".join(b36(o) for o in offsets)
            add("id " + tid)
            add("kind trip")
            add("pattern " + str(i))
            add("service " + t["service_id"])
            add("start " + str(t0))
            add("times " + times)
            add("block " + t["block_id"])
            add("head " + str(head_index[t["trip_headsign"].strip()]))
            add("")

    text = "\n".join(L) + "\n"
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(text)

    # Stats for the console
    total_pts = sum(len(pts) for pts in shapes.values())
    print(f"wrote {out_path}: {len(text)/1e6:.2f} MB, {len(pattern_trips)} patterns, {len(trips)} trips, "
          f"{len(used_stops)} stops, {len(shapes)} shapes ({total_pts} points), {len(service_ids)} services, {len(headsigns)} headsigns")


if __name__ == "__main__":
    main()
