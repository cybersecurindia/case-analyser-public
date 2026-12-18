"""Google Takeout · Location History / Timeline, all known formats:

* ``Records.json`` (2012-2024): {"locations": [{latitudeE7, longitudeE7, accuracy, source, deviceTag, activity[],
  timestamp (ISO) | timestampMs (old, ms string)}]} — can be hundreds of MB: streamed.
* Semantic Location History monthly files (``2024_APRIL.json``, localised month names):
  {"timelineObjects": [{placeVisit: {...}} | {activitySegment: {...}}]}
* On-device Timeline export (2024+): Android ``Timeline.json`` {"semanticSegments": [...], "rawSignals": [...],
  "userLocationProfile": {...}} and iOS ``location-history.json`` (top-level array of segments with 'geo:' points).

Artifacts: ``location.point`` (raw fixes, thinned — see POINT_CAP), ``location.visit`` (place, address, duration),
``location.trip`` (start/end, distance, mode). Points are reported exactly as recorded; the nearest gazetteer place is
added later by the feature layer (derived).
"""
from __future__ import annotations

import datetime as _dt
import math

from ._common import art, iter_json, iso, latlng, parse_ts

P = "Location History"
POINT_CAP = 50_000          # location.point artifacts per file (evenly decimated beyond this; counts kept in meta)
STATIONARY_M = 50.0         # consecutive fixes closer than this and within STATIONARY_S are summarised
STATIONARY_S = 600.0


def _hav_m(a, b) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371008.8 * math.asin(min(1.0, math.sqrt(h)))


class PointSink:
    """Keeps fixes evenly over time: stationary repeats are dropped; when POINT_CAP is reached every second kept
    point is discarded and the sampling stride doubles (deterministic, preserves the whole time span)."""

    def __init__(self, cap: int = POINT_CAP):
        self.cap = cap
        self.points: list[dict] = []
        self.stride = 1
        self.seen = 0
        self.significant = 0
        self.last = None
        self.first_ts = self.last_ts = None
        self.days: dict = {}

    def accept(self, pos, ts) -> bool:
        """Count the fix; True if it should be stored (then call keep() with its artifact)."""
        self.seen += 1
        if ts is not None:
            self.first_ts = ts if self.first_ts is None or ts < self.first_ts else self.first_ts
            self.last_ts = ts if self.last_ts is None or ts > self.last_ts else self.last_ts
            day = int(ts // 86400)
            self.days[day] = self.days.get(day, 0) + 1
        last = self.last
        if last is not None and ts is not None and last[1] is not None and abs(ts - last[1]) < STATIONARY_S and \
                abs(pos[0] - last[0][0]) < 0.001 and abs(pos[1] - last[0][1]) < 0.002 and \
                _hav_m(pos, last[0]) < STATIONARY_M:
            return False
        self.last = (pos, ts)
        self.significant += 1
        return not (self.significant - 1) % self.stride

    def keep(self, a: dict):
        self.points.append(a)
        if len(self.points) >= self.cap:
            self.points = self.points[::2]
            self.stride *= 2

    def add(self, a: dict, pos, ts):
        if self.accept(pos, ts):
            self.keep(a)

    def meta(self) -> dict:
        return {"raw_fixes": self.seen, "significant_fixes": self.significant, "stored_points": len(self.points),
                "sampling": (f"stationary repeats (<{int(STATIONARY_M)} m, <{int(STATIONARY_S // 60)} min) dropped; "
                             f"every {self.stride}. significant fix kept") if self.stride > 1 else
                (f"stationary repeats (<{int(STATIONARY_M)} m, <{int(STATIONARY_S // 60)} min) dropped; "
                 "all other fixes kept"),
                "first_fix": iso(self.first_ts), "last_fix": iso(self.last_ts),
                "days_with_fixes": len(self.days)}


def _activity_of(rec) -> str | None:
    acts = rec.get("activity") or rec.get("activities")
    if isinstance(acts, list) and acts:
        a0 = acts[0]
        inner = a0.get("activity") if isinstance(a0, dict) else None
        if isinstance(inner, list) and inner:
            best = max((x for x in inner if isinstance(x, dict)), key=lambda x: x.get("confidence", 0), default=None)
            return best.get("type") if best else None
        if isinstance(a0, dict):
            return a0.get("type") or a0.get("activityType")
    return None


def _record_point(rec: dict, i: int, src: str, sink: PointSink) -> None:
    pos = latlng(rec)
    if not pos:
        return
    tv = rec.get("timestamp") or rec.get("timestampMs") or rec.get("time")
    ts = None
    if isinstance(tv, str) and len(tv) >= 20 and tv[4] == "-" and tv[-1] == "Z":
        try:   # fast path for the common 'YYYY-MM-DDTHH:MM:SS(.fff)Z'
            ts = _dt.datetime.fromisoformat(tv[:19]).replace(tzinfo=_dt.timezone.utc).timestamp()
            if "." in tv[19:]:
                ts += float("0" + tv[19:-1])
            basis = "utc"
        except ValueError:
            ts = None
    if ts is None:
        ts, basis = parse_ts(tv)
    if not sink.accept(pos, ts):
        return
    data = {"lat": pos[0], "lon": pos[1], "accuracy_m": rec.get("accuracy") or rec.get("accuracyMeters"),
            "altitude_m": rec.get("altitude") or rec.get("altitudeMeters"), "source": rec.get("source"),
            "device_tag": rec.get("deviceTag"), "platform": rec.get("platformType"),
            "velocity": rec.get("velocity"), "heading": rec.get("heading"), "activity": _activity_of(rec),
            "format": src, "time_basis": "UTC" if basis in ("utc", "offset") else basis}
    sink.keep(art("location.point", ts, f"Location fix {pos[0]:.5f}, {pos[1]:.5f}", data, f"{src};n={i}", P))


def _dur(d):
    if not isinstance(d, dict):
        return None, None
    s = parse_ts(d.get("startTimestamp") or d.get("startTimestampMs"))[0]
    e = parse_ts(d.get("endTimestamp") or d.get("endTimestampMs"))[0]
    return s, e


def _visit(start, end, pos, data: dict, loc: str):
    name = data.get("name") or data.get("address") or data.get("semantic_type") or "place"
    dur = (end - start) / 60 if start is not None and end is not None else None
    data = {**data, "start": iso(start), "end": iso(end), "duration_min": round(dur, 1) if dur is not None else None}
    if pos:
        data["lat"], data["lon"] = pos
    return art("location.visit", start, f"Visit: {name}" + (f" ({round(dur)} min)" if dur is not None else ""),
               data, loc, P)


def _trip(start, end, a_pos, b_pos, data: dict, loc: str):
    data = {**data, "start": iso(start), "end": iso(end)}
    if a_pos:
        data["start_lat"], data["start_lon"] = a_pos
        data["lat"], data["lon"] = a_pos
    if b_pos:
        data["end_lat"], data["end_lon"] = b_pos
    if data.get("distance_m") is None and a_pos and b_pos:
        data["distance_m"] = round(_hav_m(a_pos, b_pos))
        data["distance_basis"] = "straight line between start and end (derived)"
    km = (data.get("distance_m") or 0) / 1000
    mode = (data.get("mode") or "moving").replace("_", " ").lower()
    return art("location.trip", start, f"Trip ({mode}) {km:.1f} km", data, loc, P)


def semantic_object(o: dict, i: int, src: str, out: list):
    if "placeVisit" in o:
        v = o["placeVisit"] or {}
        loc = v.get("location") or {}
        s, e = _dur(v.get("duration"))
        out.append(_visit(s, e, latlng(loc), {
            "name": loc.get("name"), "address": loc.get("address"), "place_id": loc.get("placeId"),
            "semantic_type": loc.get("semanticType"), "confidence": v.get("visitConfidence") or v.get("placeConfidence"),
            "location_confidence": loc.get("locationConfidence"), "device_tag": loc.get("sourceInfo", {}).get("deviceTag")
            if isinstance(loc.get("sourceInfo"), dict) else None, "format": src}, f"{src};visit={i}"))
        for j, cv in enumerate(v.get("childVisits") or []):
            if isinstance(cv, dict):
                semantic_object({"placeVisit": cv}, f"{i}.{j}", src, out)
    elif "activitySegment" in o:
        a = o["activitySegment"] or {}
        s, e = _dur(a.get("duration"))
        out.append(_trip(s, e, latlng(a.get("startLocation")), latlng(a.get("endLocation")), {
            "mode": a.get("activityType"), "confidence": a.get("confidence"), "distance_m": a.get("distance"),
            "waypoints": len(((a.get("waypointPath") or {}).get("waypoints")) or []), "format": src},
            f"{src};segment={i}"))


def timeline_segment(seg: dict, i: int, src: str, out: list, sink: PointSink | None):
    s = parse_ts(seg.get("startTime"))[0]
    e = parse_ts(seg.get("endTime"))[0]
    off = seg.get("startTimeTimezoneUtcOffsetMinutes")
    if "visit" in seg:
        v = seg["visit"] or {}
        tc = v.get("topCandidate") or {}
        out.append(_visit(s, e, latlng(tc.get("placeLocation")), {
            "place_id": tc.get("placeId") or tc.get("placeID"), "semantic_type": tc.get("semanticType"),
            "confidence": tc.get("probability") or v.get("probability"), "hierarchy_level": v.get("hierarchyLevel"),
            "utc_offset_min": off, "format": src}, f"{src};segment={i}"))
    elif "activity" in seg:
        a = seg["activity"] or {}
        tc = a.get("topCandidate") or {}
        out.append(_trip(s, e, latlng(a.get("start")), latlng(a.get("end")), {
            "mode": tc.get("type"), "confidence": tc.get("probability") or a.get("probability"),
            "distance_m": _f(a.get("distanceMeters")), "utc_offset_min": off, "format": src}, f"{src};segment={i}"))
    elif "timelinePath" in seg and sink is not None:
        for j, p in enumerate(seg.get("timelinePath") or []):
            if not isinstance(p, dict):
                continue
            pos = latlng(p.get("point"))
            if not pos:
                continue
            t = parse_ts(p.get("time"))[0]
            if t is None and s is not None and p.get("durationMinutesOffsetFromStartTime") is not None:
                t = s + 60 * (_f(p.get("durationMinutesOffsetFromStartTime")) or 0)
            a = art("location.point", t, f"Location fix {pos[0]:.5f}, {pos[1]:.5f}",
                    {"lat": pos[0], "lon": pos[1], "format": src, "kind": "timelinePath"}, f"{src};segment={i};p={j}", P)
            sink.add(a, pos, t)


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse_stream(f, kind: str, limit: int, cap: int = POINT_CAP) -> dict:
    """kind: 'records' | 'semantic' | 'timeline' | 'timeline_ios'."""
    sink = PointSink(min(cap, limit))
    other: list = []
    profile = []
    n = 0
    for key, v, is_el in iter_json(f):
        if not isinstance(v, (dict, list)):
            continue
        n += 1
        if kind == "records" and key in ("locations", None) and isinstance(v, dict):
            _record_point(v, n, "records", sink)
        elif kind == "semantic" and key == "timelineObjects" and isinstance(v, dict):
            if len(other) < limit:
                semantic_object(v, n, "semantic", other)
        elif kind in ("timeline", "timeline_ios"):
            if key in ("semanticSegments", None) and isinstance(v, dict):
                if len(other) < limit:
                    timeline_segment(v, n, "timeline", other, sink)
            elif key == "rawSignals" and isinstance(v, dict) and isinstance(v.get("position"), dict):
                pp = v["position"]
                pos = latlng(pp.get("LatLng") or pp.get("latLng"))
                if pos:
                    t = parse_ts(pp.get("timestamp"))[0]
                    a = art("location.point", t, f"Location fix {pos[0]:.5f}, {pos[1]:.5f}",
                            {"lat": pos[0], "lon": pos[1], "accuracy_m": pp.get("accuracyMeters"),
                             "altitude_m": pp.get("altitudeMeters"), "source": pp.get("source"),
                             "format": "timeline-raw"}, f"timeline;raw={n}", P)
                    sink.add(a, pos, t)
            elif key == "userLocationProfile" and isinstance(v, dict):
                for j, fp in enumerate(v.get("frequentPlaces") or []):
                    if isinstance(fp, dict):
                        pos = latlng(fp.get("placeLocation"))
                        a = art("location.visit", None, f"Frequent place: {fp.get('label') or fp.get('placeId')}",
                                {"name": fp.get("label"), "place_id": fp.get("placeId"), "kind": "frequent_place",
                                 "semantic_type": fp.get("label"), "format": "timeline-profile",
                                 **({"lat": pos[0], "lon": pos[1]} if pos else {})}, f"timeline;frequentPlace={j}", P)
                        profile.append(a)
    arts = sink.points + other[:limit] + profile
    visits = sum(1 for a in other if a["type"] == "location.visit")
    trips = sum(1 for a in other if a["type"] == "location.trip")
    meta = {"takeout_product": P, "takeout_kind": f"location.{kind}", "location_format": kind,
            "visits": visits, "trips": trips, **sink.meta()}
    lines = [f"Google Takeout · Location History ({kind})",
             f"Raw fixes: {sink.seen}; stored points: {len(sink.points)}; visits: {visits}; trips: {trips}",
             f"Fix range: {meta['first_fix'] or '-'} .. {meta['last_fix'] or '-'}"]
    for a in other[:20000]:
        d = a["data"]
        lines.append(f"{iso(a['ts']) or '-'}  {a['title']}  {d.get('address') or ''}")
    for day, c in sorted(sink.days.items())[:5000]:
        lines.append(f"{iso(day * 86400)[:10]}: {c} fixes")
    return {"artifacts": arts, "text": "\n".join(lines), "meta": meta}
