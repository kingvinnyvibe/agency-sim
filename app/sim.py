"""The living city: map layout, simulated clock, seasons and each agent's daily routine.

Everything here is pure computation; no API calls. The server is authoritative: the browser
draws what /api/state returns and interpolates between polls.
"""

from collections import deque
from functools import lru_cache

from . import agents as agents_mod
from . import config, db

# ---------------------------------------------------------------- map layout
W, H = 49, 37
ROAD_ROWS = [2, 10, 18, 26, 34]
ROAD_COLS = [2, 13, 24, 35, 46]
SEASONS = ["spring", "summer", "autumn", "winter"]
# Daylight (sunrise, sunset) in minutes, per season.
DAYLIGHT = {"spring": (390, 1170), "summer": (330, 1260), "autumn": (420, 1110), "winter": (465, 1020)}
MIN_PER_TILE = 1.2
DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _is_road(x, y):
    return (y in ROAD_ROWS and ROAD_COLS[0] <= x <= ROAD_COLS[-1]) or \
           (x in ROAD_COLS and ROAD_ROWS[0] <= y <= ROAD_ROWS[-1])


@lru_cache(maxsize=1)
def layout() -> dict:
    """Blocks between roads hold 6 lots each (3 on the top edge, 3 on the bottom edge)."""
    lots = []
    for bi in range(4):
        for bj in range(4):
            r0, r1 = ROAD_ROWS[bi], ROAD_ROWS[bi + 1]
            c0 = ROAD_COLS[bj]
            for side in ("top", "bottom"):
                for k in range(3):
                    x = c0 + 1 + k * 3
                    y = r0 + 1 if side == "top" else r1 - 3
                    door = (x + 1, r0 if side == "top" else r1)
                    lots.append({"block": (bi, bj), "x": x, "y": y, "w": 3, "h": 3, "door": door})
    by_block = {}
    for lot in lots:
        by_block.setdefault(lot["block"], []).append(lot)

    places = {}

    def put(pid, lot, kind, name, color=None, sector=None):
        places[pid] = {"id": pid, "kind": kind, "name": name, "x": lot["x"], "y": lot["y"], "w": 3, "h": 3,
                       "door": list(lot["door"]), "color": color, "sector": sector}

    office_lots = by_block[(1, 1)] + by_block[(1, 2)]
    offices = [("hq", "Agency HQ")] + [(s, n) for s, n, _ in config.SECTORS]
    for (sid, name), lot in zip(offices, office_lots):
        put(f"office-{sid}", lot, "office", name if sid == "hq" else f"{name} office", config.SECTOR_COLORS[sid], sid)
    put("eat-diner", office_lots[11], "eatery", "Main Street Diner", "#e53935")
    centre_south = by_block[(2, 2)]
    put("eat-noodles", centre_south[0], "eatery", "Noodle Bar", "#ef6c00")
    put("eat-cafe", centre_south[4], "eatery", "Corner Café", "#8d6e63")
    shops = [centre_south[i] for i in (1, 2, 3, 5)]
    for i, lot in enumerate(shops):
        put(f"shop-{i + 1}", lot, "shop", ["Bookshop", "Grocery", "Gym", "Bakery"][i], "#90a4ae")
    park = {"x": ROAD_COLS[1] + 1, "y": ROAD_ROWS[2] + 1, "w": 10, "h": 7}

    outer = [b for b in sorted(by_block) if b not in {(1, 1), (1, 2), (2, 1), (2, 2)}]
    home_lots = [lot for b in outer for lot in by_block[b]]
    # Spread homes around the outer ring: take every other lot first, then fill gaps.
    order = home_lots[::2] + home_lots[1::2]
    for i, lot in enumerate(order[:31]):
        put(f"home-{i + 1:02d}", lot, "home", f"House {i + 1}", None)
    empty = [{"x": lot["x"], "y": lot["y"]} for lot in order[31:]]

    roads = [[x, y] for y in range(H) for x in range(W) if _is_road(x, y)]
    return {"w": W, "h": H, "road_rows": ROAD_ROWS, "road_cols": ROAD_COLS, "places": places,
            "park": park, "empty_lots": empty, "roads_count": len(roads)}


@lru_cache(maxsize=4096)
def path(a: tuple, b: tuple) -> tuple:
    """Shortest road path between two door tiles (BFS on the road grid)."""
    if a == b:
        return (a,)
    prev = {a: None}
    dq = deque([a])
    while dq:
        cur = dq.popleft()
        if cur == b:
            break
        x, y = cur
        for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
            if (nx, ny) not in prev and 0 <= nx < W and 0 <= ny < H and _is_road(nx, ny):
                prev[(nx, ny)] = cur
                dq.append((nx, ny))
    out, cur = [], b
    while cur is not None:
        out.append(cur)
        cur = prev.get(cur)
    return tuple(reversed(out))


def place_door(pid: str) -> tuple:
    return tuple(layout()["places"][pid]["door"])


def drive_minutes(from_pid: str, to_pid: str, depart_minute_of_day: float, weekday: bool) -> float:
    tiles = len(path(place_door(from_pid), place_door(to_pid)))
    base = max(8.0, tiles * MIN_PER_TILE)
    # Traffic: rush hours on weekdays are slower.
    m = depart_minute_of_day
    if weekday and (465 <= m <= 555 or 1005 <= m <= 1095):
        base *= 1.5
    return round(base, 1)


@lru_cache(maxsize=64)
def nearest_eatery(office_pid: str) -> str:
    eats = [p for p in layout()["places"] if p.startswith("eat-")]
    return min(eats, key=lambda e: len(path(place_door(office_pid), place_door(e))))


# ---------------------------------------------------------------- clock
def hhmm(minute: float) -> str:
    m = int(minute) % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


def parse_hhmm(s: str) -> int:
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def calendar(sim_minutes: float, season_days: int) -> dict:
    day = int(sim_minutes // 1440)
    mod = sim_minutes % 1440
    season = SEASONS[(day // max(1, season_days)) % 4]
    rise, sset = DAYLIGHT[season]
    if mod < rise - 45 or mod > sset + 45:
        phase = "night"
    elif mod < rise + 45:
        phase = "dawn"
    elif mod < 690:
        phase = "morning"
    elif mod < 810:
        phase = "noon"
    elif mod < sset - 45:
        phase = "afternoon"
    else:
        phase = "evening"
    # 0 = full night, 1 = full day, smooth over a 90-minute twilight.
    if mod <= rise - 45 or mod >= sset + 45:
        light = 0.0
    elif mod < rise + 45:
        light = (mod - (rise - 45)) / 90
    elif mod > sset - 45:
        light = ((sset + 45) - mod) / 90
    else:
        light = 1.0
    # Deterministic daily weather.
    h = (day * 2654435761) % 100
    if season == "winter":
        weather = "snow" if h < 45 else "clear"
    elif season in ("spring", "autumn"):
        weather = "rain" if h < 30 else "clear"
    else:
        weather = "rain" if h < 10 else "clear"
    weekday_idx = day % 7
    return {"day": day + 1, "weekday": DAY_NAMES[weekday_idx], "is_weekend": weekday_idx >= 5,
            "time": hhmm(mod), "minute_of_day": mod, "season": season, "phase": phase,
            "light": round(light, 3), "sunrise": hhmm(rise), "sunset": hhmm(sset), "weather": weather,
            "season_day": day % max(1, season_days) + 1}


# ---------------------------------------------------------------- daily routine
def _segments(agent: dict, day: int, settings: dict) -> list[dict]:
    """The agent's plan for one day, as contiguous segments [start, end) in minute-of-day."""
    s = agent["sched_min"]
    home = agent["home"]
    office = f"office-{agent['office']}"
    weekend = settings.get("weekends_off", True) and day % 7 >= 5
    segs = []

    def seg(start, end, activity, place=None, frm=None, to=None):
        if end > start:
            segs.append({"start": start, "end": end, "activity": activity, "place": place, "from": frm, "to": to})

    wake = s["wake"] + (75 if weekend else 0)
    seg(0, wake, "sleeping", home)
    bfast = max(s["breakfast"] + (60 if weekend else 0), wake + 10)
    seg(wake, bfast, "getting ready", home)
    seg(bfast, bfast + 30, "eating breakfast", home)
    if weekend:
        seg(bfast + 30, s["dinner"], "weekend at home", home)
    else:
        arrive = parse_hhmm(settings.get("work_start", "09:00")) + s["work_offset"]
        leave = parse_hhmm(settings.get("work_end", "17:00")) + s["work_offset"]
        d1 = drive_minutes(home, office, arrive - 30, True)
        depart = max(bfast + 30, arrive - d1)
        seg(bfast + 30, depart, "at home", home)
        seg(depart, depart + d1, "driving to work", None, home, office)
        lunch, llen = s["lunch"], s["lunch_minutes"]
        eat = nearest_eatery(office)
        dl = drive_minutes(office, eat, lunch, True)
        seg(depart + d1, lunch, "working", office)
        if 2 * dl + 20 <= llen:
            seg(lunch, lunch + dl, "driving to lunch", None, office, eat)
            seg(lunch + dl, lunch + llen - dl, "lunch break", eat)
            seg(lunch + llen - dl, lunch + llen, "driving back to work", None, eat, office)
        else:
            seg(lunch, lunch + llen, "lunch break", office)
        seg(lunch + llen, leave, "working", office)
        d2 = drive_minutes(office, home, leave, True)
        seg(leave, leave + d2, "driving home", None, office, home)
        seg(leave + d2, s["dinner"], "relaxing at home", home)
    seg(s["dinner"], s["dinner"] + 45, "eating dinner", home)
    seg(s["dinner"] + 45, s["sleep"], "relaxing at home", home)
    seg(s["sleep"], 1440, "sleeping", home)
    return segs


def activity(agent: dict, sim_minutes: float, settings: dict) -> dict:
    day = int(sim_minutes // 1440)
    mod = sim_minutes % 1440
    for sg in _segments(agent, day, settings):
        if sg["start"] <= mod < sg["end"]:
            out = {"activity": sg["activity"], "place": sg["place"]}
            if sg["from"]:
                base = day * 1440
                out.update({"from": sg["from"], "to": sg["to"], "t0": base + sg["start"], "t1": base + sg["end"],
                            "path": [list(p) for p in path(place_door(sg["from"]), place_door(sg["to"]))]})
            out["at_work"] = sg["activity"] == "working" and sg["place"] == f"office-{agent['office']}"
            return out
    return {"activity": "sleeping", "place": agent["home"], "at_work": False}


def is_working(agent_id: str, sim_minutes: float, settings: dict | None = None) -> bool:
    a = agents_mod.get(agent_id)
    if not a:
        return False
    return activity(a, sim_minutes, settings or db.all_settings())["at_work"]


def place_name(pid: str | None) -> str:
    if not pid:
        return "on the road"
    p = layout()["places"].get(pid)
    return p["name"] if p else pid
