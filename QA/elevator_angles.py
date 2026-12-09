import argparse
import csv
import math
import re
import sys
from itertools import combinations

import osmium

PEDESTRIAN = {"footway", "path", "corridor", "steps", "pedestrian", "platform", "living_street", "cycleway", "service", "residential", "track"}
SAME_SIDE_MAX = 30.0
OPPOSITE_MIN = 150.0
EARTH = 6371008.8


def is_elevator(tags):
    return tags.get("highway") == "elevator" or tags.get("amenity") == "elevator"


def walkable(tags):
    if tags.get("highway") in PEDESTRIAN:
        return True
    return tags.get("railway") == "platform" or tags.get("public_transport") == "platform"


def parse_levels(raw):
    values = []
    for part in raw.replace(",", ".").split(";"):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r"(-?\d+(?:\.\d+)?)-(-?\d+(?:\.\d+)?)", part)
        try:
            values.append(float(part) if not m else float(m.group(1)))
            if m:
                values.append(float(m.group(2)))
        except ValueError:
            return None
    return values or None


class Elevators(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.nodes = {}

    def node(self, n):
        if is_elevator(n.tags):
            self.nodes[n.id] = {"lat": n.location.lat, "lon": n.location.lon, "tags": dict(n.tags)}


class Ways(osmium.SimpleHandler):
    def __init__(self, targets):
        super().__init__()
        self.targets = targets
        self.arms = {nid: [] for nid in targets}

    def way(self, w):
        if not walkable(w.tags):
            return
        refs = [n.ref for n in w.nodes]
        hits = [i for i, ref in enumerate(refs) if ref in self.targets]
        if not hits:
            return
        coords = [(n.location.lat, n.location.lon) if n.location.valid() else None for n in w.nodes]
        tags = dict(w.tags)
        for i in hits:
            for step in (-1, 1):
                j = i + step
                if not 0 <= j < len(refs) or refs[j] == refs[i]:
                    continue
                self.arms[refs[i]].append({"way": w.id, "tags": tags, "path": coords[i::step] if step == 1 else coords[i::-1], "next": refs[j]})


def local_xy(origin, point):
    lat0, lon0 = origin
    lat, lon = point
    x = math.radians(lon - lon0) * EARTH * math.cos(math.radians(lat0))
    y = math.radians(lat - lat0) * EARTH
    return x, y


def arm_vector(origin, path):
    if len(path) < 2 or path[1] is None:
        return None
    xy = local_xy(origin, path[1])
    return xy if math.hypot(*xy) > 0 else None


def angle_between(a, b):
    na, nb = math.hypot(*a), math.hypot(*b)
    if na == 0 or nb == 0:
        return None
    c = max(-1.0, min(1.0, (a[0] * b[0] + a[1] * b[1]) / (na * nb)))
    return math.degrees(math.acos(c))


def label(tags):
    hw = tags.get("highway") or "platform"
    lv = tags.get("level", "")
    return f"{hw} level={lv}" if lv else hw


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("pbf")
    parser.add_argument("--out", default="elevator_angles.csv")
    parser.add_argument("--same-max", type=float, default=SAME_SIDE_MAX)
    parser.add_argument("--opposite-min", type=float, default=OPPOSITE_MIN)
    args = parser.parse_args()

    elevators = Elevators()
    elevators.apply_file(args.pbf)
    ways = Ways(set(elevators.nodes))
    ways.apply_file(args.pbf, locations=True)

    rows = []
    stats = {"elevators": len(elevators.nodes), "no_arm": 0, "one_arm": 0, "checked": 0, "ambiguous": 0, "level_order": 0}
    for nid, node in sorted(elevators.nodes.items()):
        origin = (node["lat"], node["lon"])
        raw_level = node["tags"].get("level", "")
        levels = parse_levels(raw_level) if raw_level else None
        bad_order = bool(levels) and levels != sorted(levels)
        if bad_order:
            stats["level_order"] += 1
        arms = [(arm, arm_vector(origin, arm["path"])) for arm in ways.arms[nid]]
        arms = [(arm, v) for arm, v in arms if v is not None]
        if not arms:
            stats["no_arm"] += 1
        elif len(arms) == 1:
            stats["one_arm"] += 1
        else:
            stats["checked"] += 1
        ambiguous = []
        for (a, va), (b, vb) in combinations(arms, 2):
            angle = angle_between(va, vb)
            if angle is not None and args.same_max < angle < args.opposite_min:
                ambiguous.append((angle, a, b))
        if ambiguous:
            stats["ambiguous"] += 1
        if ambiguous or bad_order:
            worst = min(ambiguous, key=lambda t: abs(t[0] - 90)) if ambiguous else None
            rows.append({
                "elevator": nid,
                "url": f"https://www.openstreetmap.org/node/{nid}",
                "problem": " + ".join(p for p, on in (("angle ambigu", bool(ambiguous)), ("ordre des niveaux", bad_order)) if on),
                "angle": round(worst[0]) if worst else "",
                "way_a": f"w{worst[1]['way']} {label(worst[1]['tags'])}" if worst else "",
                "way_b": f"w{worst[2]['way']} {label(worst[2]['tags'])}" if worst else "",
                "ambiguous_pairs": len(ambiguous),
                "arms": len(arms),
                "level": raw_level,
                "underground": "yes" if levels and min(levels) < 0 else "",
                "name": node["tags"].get("name", ""),
                "lat": round(node["lat"], 6),
                "lon": round(node["lon"], 6),
            })
    with open(args.out, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()) if rows else ["elevator"])
        writer.writeheader()
        writer.writerows(rows)
    for key, value in stats.items():
        print(f"{key}: {value}", file=sys.stderr)


if __name__ == "__main__":
    main()
