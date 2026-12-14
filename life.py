"""Whole-life weekly planner (pure functions, no Telegram, no I/O).

A plan is built in this order:
  1. Fixed blocks (work hours, routines) and one-off events are pinned first.
  2. Life areas (partner, family, exercise, side project, down time) get their
     weekly hours as blocks, placed in each area's preferred part of the day.
  3. Personal tasks go into free time; side-project tasks are attached to the
     side-project blocks.
  4. Work tasks are not time-slotted: each work day gets a short "work list"
     to pick from on demand during work hours.
Every block keeps a buffer after the previous one (ADHD-friendly transitions).
"""

import copy
import math
from collections import defaultdict
from datetime import timedelta

ALL_DAYS = [0, 1, 2, 3, 4, 5, 6]
DAY_ABBR = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

DEFAULT_LIFE = {
    "day_start": "07:00",
    "day_end":   "23:00",
    "buffer":    10,          # minutes kept free after each block
    "fixed": [
        {"name": "Morning routine", "area": "routine", "days": ALL_DAYS,        "start": "07:00", "end": "07:30"},
        {"name": "Work",            "area": "work",    "days": [0, 1, 2, 3, 4], "start": "08:30", "end": "16:30"},
        {"name": "Wind down — screens off", "area": "routine", "days": ALL_DAYS, "start": "22:30", "end": "23:00"},
    ],
    # Placement order matters: earlier areas get first pick of the time.
    "areas": {
        "partner":  {"label": "Partner time", "emoji": "❤️", "hours": 6, "block": 120, "when": "evening"},
        "family":   {"label": "Family time",     "emoji": "👨‍👩‍👧", "hours": 4, "block": 120, "when": "weekend"},
        "exercise": {"label": "Exercise",        "emoji": "🏃", "hours": 3, "block": 45,  "when": "afternoon"},
        "side":     {"label": "Side project",    "emoji": "🛠", "hours": 5, "block": 90,  "when": "evening"},
        "downtime": {"label": "Down time",       "emoji": "🛋", "hours": 6, "block": 60,  "when": "any"},
    },
    "briefs": {"morning": "07:30", "afternoon": "13:00", "evening": "21:00"},
    "review": {"day": 6, "time": "18:00"},  # Sunday 18:00
}

# Parts of the day an area can prefer, as (start, end) minutes after midnight.
WHEN_RANGES = {
    "morning":   (0, 12 * 60),
    "afternoon": (12 * 60, 18 * 60),
    "evening":   (18 * 60, 24 * 60),
    "any":       (0, 24 * 60),
    "weekend":   (10 * 60, 20 * 60),
}
WHEN_CHOICES = list(WHEN_RANGES)
PERSONAL_PREFERRED = object()   # marker: after work on weekdays, daytime at weekends

WORK_CATEGORIES = {"deep", "review", "planning", "calls", "admin"}
WORK_LIST_LOAD  = 0.7   # fill work lists to 70% of work hours: meetings and interruptions happen


def merge_life(saved):
    """Defaults + whatever the user saved (saved wins, unknown keys kept)."""
    life = copy.deepcopy(DEFAULT_LIFE)
    if saved:
        for k, v in saved.items():
            life[k] = copy.deepcopy(v)
    return life


def to_min(hhmm):
    h, m = map(int, hhmm.split(":"))
    return h * 60 + m


def to_hhmm(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def parse_days(text):
    """'weekdays' / 'weekend' / 'daily' / 'mon-fri' / 'mon,wed,fri' → sorted day numbers."""
    t = text.lower().strip()
    if t in ("daily", "everyday", "all"):
        return ALL_DAYS[:]
    if t == "weekdays":
        return [0, 1, 2, 3, 4]
    if t in ("weekend", "weekends"):
        return [5, 6]
    abbr = [d.lower() for d in DAY_ABBR]
    days = set()
    for part in t.split(","):
        part = part.strip()[:7]
        if "-" in part:
            a, b = (p.strip()[:3] for p in part.split("-", 1))
            i, j = abbr.index(a), abbr.index(b)
            k = i
            while True:
                days.add(k)
                if k == j:
                    break
                k = (k + 1) % 7
        else:
            days.add(abbr.index(part[:3]))
    return sorted(days)


def fmt_days(days):
    days = sorted(days)
    if days == ALL_DAYS:
        return "daily"
    if days == [0, 1, 2, 3, 4]:
        return "weekdays"
    if days == [5, 6]:
        return "weekend"
    return ",".join(DAY_ABBR[d] for d in days)


# ─── free-time bookkeeping ──────────────────────────────────────────────────

class Day:
    def __init__(self, day_date, life):
        self.date  = day_date
        self.start = to_min(life["day_start"])
        self.end   = to_min(life["day_end"])
        self.buf   = life.get("buffer", 10)
        self.items = []    # dicts with start/end in minutes while planning
        self.busy  = []    # (start, end) minutes

    def block(self, start, end):
        self.busy.append((start, end))
        self.busy.sort()

    def free_windows(self, not_before=0):
        """Free (start, end) windows; a buffer is kept after every busy block."""
        cursor = max(self.start, not_before)
        out = []
        for s, e in self.busy:
            if s > cursor:
                out.append((cursor, s))
            cursor = max(cursor, e + self.buf)
        if cursor < self.end:
            out.append((cursor, self.end))
        return [(s, e) for s, e in out if e > s]

    def find_slot(self, minutes, rng=(0, 24 * 60), not_before=0):
        lo, hi = rng
        for s, e in self.free_windows(not_before):
            s2, e2 = max(s, lo), min(e, hi)
            if e2 - s2 >= minutes:
                return s2
        return None

    def minutes_planned(self):
        return sum(i["_end"] - i["_start"] for i in self.items if i["kind"] != "fixed")


def _area_day_order(days, area_key, area, counts):
    """Days to try for the next block of an area: preferred, least-used first."""
    def key(d):
        weekend_pref = 0
        if area["when"] == "weekend":
            weekend_pref = 0 if d.date.weekday() >= 5 else 1
        return (weekend_pref, counts[(area_key, d.date)], d.minutes_planned(), d.date)
    return sorted(days, key=key)


def build_plan(start_date, life, tasks, events, now=None, n_days=7, kept=()):
    """Return a plan dict for n_days starting at start_date.

    tasks:  task dicts (id, title, done, priority, duration_minutes, category, deadline,
            and optionally day YYYY-MM-DD, time HH:MM, part morning/afternoon/evening)
            A task with day + time is pinned there like an event; a task with a day
            is planned on that day; one with only a part goes in that part of a day.
    events: one-off events (date YYYY-MM-DD, start, end, title)
    now:    datetime; blocks on start_date are not placed before it.
    kept:   area and task blocks on start_date the user already marked or started: they stay
            where they are, count towards the area's hours, and aren't planned again that day.
    """
    days = [Day(start_date + timedelta(days=i), life) for i in range(n_days)]
    not_before = {}
    if now and now.date() == start_date:
        not_before[start_date] = now.hour * 60 + now.minute

    # 1. fixed blocks + events
    for d in days:
        for f in life["fixed"]:
            if d.date.weekday() in f["days"]:
                s, e = to_min(f["start"]), to_min(f["end"])
                d.block(s, e)
                d.items.append({"kind": "fixed", "area": f["area"], "title": f["name"], "_start": s, "_end": e})
        for ev in events:
            if ev["date"] == d.date.isoformat():
                s, e = to_min(ev["start"]), to_min(ev["end"])
                d.block(s, e)
                d.items.append({"kind": "event", "area": "event", "title": ev["title"], "_start": s, "_end": e})

    kept_count = defaultdict(int)
    for i in kept:
        s, e = to_min(i["start"]), to_min(i["end"])
        days[0].block(s, e)
        days[0].items.append({**i, "_start": s, "_end": e})
        if i["kind"] == "area":
            kept_count[i["area"]] += 1
    not_today = {i["task_id"] for i in kept if i.get("task_id")}
    now_hm = to_hhmm(not_before.get(start_date, 0))
    live = [i for i in kept if not i.get("status") and i["end"] > now_hm]    # started, still going
    running = {i["task_id"] for i in live if i.get("task_id")}
    running_titles = {title for i in live for title in i.get("tasks", [])}
    kept_slots = {(i["start"], i["title"]) for i in kept}

    def takes_tasks(d, i):
        """A side-project block that can still get tasks (kept blocks have theirs)."""
        return (i["kind"] == "area" and i["area"] == "side"
                and not (d is days[0] and (to_hhmm(i["_start"]), i["title"]) in kept_slots))

    overflow = []
    by_date = {d.date.isoformat(): d for d in days}
    last = days[-1].date.isoformat()
    pending = [t for t in tasks if not t.get("done") and t["id"] not in running
               and not (t["id"] in not_today and t.get("day") == start_date.isoformat())]
    # a chosen day before this plan's first day no longer applies; one after it is for a later plan
    later = {t["id"] for t in pending if (t.get("day") or "") > last}
    pending = [t for t in pending if t["id"] not in later]
    pinned = [t for t in pending if t.get("time") and t.get("day") in by_date]
    for t in pinned:
        d = by_date[t["day"]]
        s = to_min(t["time"])
        e = min(24 * 60 - 1, s + max(15, int(t.get("duration_minutes", 60))))
        d.block(s, e)
        d.items.append({"kind": "task", "area": "personal" if t.get("category") in ("personal", None) else t.get("category"),
                        "title": t["title"], "task_id": t["id"], "_start": s, "_end": e})
    pinned_ids = {t["id"] for t in pinned}
    pending = [t for t in pending if t["id"] not in pinned_ids]

    def chosen_day(t):
        return by_date.get(t.get("day") or "")

    def slot_task(t, choices, kind_area="personal"):
        """Place t in the first (day, range) with room. Returns True if placed."""
        mins = max(15, int(t.get("duration_minutes", 60)))
        for d, rng in choices:
            if t["id"] in not_today and d is days[0]:
                continue
            if rng is PERSONAL_PREFERRED:
                rng = WHEN_RANGES["weekend"] if d.date.weekday() >= 5 else (17 * 60, 24 * 60)
            slot = d.find_slot(mins, rng, not_before.get(d.date, 0))
            if slot is not None:
                d.block(slot, slot + mins)
                d.items.append({"kind": "task", "area": kind_area, "title": t["title"],
                                "task_id": t["id"], "_start": slot, "_end": slot + mins})
                return True
        return False

    def personal_choices(t):
        part = WHEN_RANGES.get(t.get("part") or "")
        if chosen_day(t):
            ds = [chosen_day(t)]
        else:
            ds = sorted(days, key=lambda d: (d.minutes_planned(), d.date))
        ranges = [part, WHEN_RANGES["any"]] if part else [PERSONAL_PREFERRED, WHEN_RANGES["any"]]
        return [(d, rng) for rng in ranges for d in ds]

    # 1b. tasks on a day they chose get their slot before life areas take the time
    early = set()
    for t in sorted(pending, key=_task_sort_key):
        if not chosen_day(t):
            continue
        cat = t.get("category", "deep")
        if cat == "personal" or (cat in WORK_CATEGORIES and chosen_day(t).date.weekday() not in
                                 {d for f in life["fixed"] if f["area"] == "work" for d in f["days"]}):
            if not slot_task(t, personal_choices(t), "personal" if cat == "personal" else "work"):
                overflow.append(t["title"])
            early.add(t["id"])
    pending = [t for t in pending if t["id"] not in early]


    # 2. life areas
    counts = defaultdict(int)
    for key, area in life["areas"].items():
        block = max(15, int(area["block"]))
        total = int(round(area["hours"] * 60))
        n_blocks = math.ceil(total / block) if total > 0 else 0
        n_blocks = max(0, n_blocks - kept_count[key])
        counts[(key, days[0].date)] = kept_count[key]
        rng = WHEN_RANGES.get(area["when"], WHEN_RANGES["any"])
        for _ in range(n_blocks):
            placed = False
            for d in _area_day_order(days, key, area, counts):
                nb = not_before.get(d.date, 0)
                if counts[(key, d.date)] >= 2:      # at most 2 blocks of an area per day
                    continue
                slot = d.find_slot(block, rng, nb)
                if slot is None and area["when"] != "weekend":
                    continue
                if slot is None:
                    slot = d.find_slot(block, WHEN_RANGES["any"], nb)
                    if slot is None:
                        continue
                d.block(slot, slot + block)
                d.items.append({"kind": "area", "area": key, "title": area["label"],
                                "_start": slot, "_end": slot + block, "tasks": []})
                counts[(key, d.date)] += 1
                placed = True
                break
            if not placed:
                overflow.append(f"{area['label']} ({block} min block)")

    pending.sort(key=_task_sort_key)

    # 3a. side-project tasks ride on side-project blocks (on their chosen day, if any)
    side_blocks = [i for d in days for i in sorted(d.items, key=lambda i: i["_start"])
                   if takes_tasks(d, i)]
    side_tasks = [t for t in pending if t.get("category") == "side" and t["title"] not in running_titles]
    bi = 0
    for t in side_tasks:
        if chosen_day(t):
            same_day = [i for i in sorted(chosen_day(t).items, key=lambda i: i["_start"])
                        if takes_tasks(chosen_day(t), i)]
            if same_day:
                same_day[0]["tasks"].append(t["title"])
            elif not slot_task(t, personal_choices(t), "side"):
                overflow.append(t["title"])
            continue
        if not side_blocks:
            overflow.append(t["title"])
            continue
        side_blocks[bi % len(side_blocks)]["tasks"].append(t["title"])
        bi += 1

    # 3b. personal tasks into free time (outside work), spread across days;
    # ones with a chosen day first, so flexible ones don't take their room
    personal = [t for t in pending if t.get("category") == "personal"]
    personal.sort(key=lambda t: (not chosen_day(t), not t.get("part")))
    for t in personal:
        if not slot_task(t, personal_choices(t)):
            overflow.append(t["title"])

    # 4. work lists
    work_cap = {}
    for d in days:
        mins = sum(i["_end"] - i["_start"] for i in d.items if i["kind"] == "fixed" and i["area"] == "work")
        if d.date in not_before:
            end = max((i["_end"] for i in d.items if i["kind"] == "fixed" and i["area"] == "work"), default=0)
            mins = min(mins, max(0, end - not_before[d.date]))
        if mins > 0:
            work_cap[d.date] = int(mins * WORK_LIST_LOAD)
    work_lists = defaultdict(list)
    load = defaultdict(int)
    for t in (t for t in pending if t.get("category", "deep") in WORK_CATEGORIES):
        mins = int(t.get("duration_minutes", 90))
        if (d := chosen_day(t)):
            if d.date in work_cap:          # their choice wins over the 70% cap
                load[d.date] += mins
                work_lists[d.date].append({"task_id": t["id"], "title": t["title"], "minutes": mins,
                                           "priority": t.get("priority", "medium")})
            elif not slot_task(t, personal_choices(t), "work"):   # e.g. a work task on Saturday
                overflow.append(t["title"])
            continue
        fits = [dt for dt in sorted(work_cap) if load[dt] + mins <= work_cap[dt]]
        if not fits:
            overflow.append(t["title"])
            continue
        dt = fits[0]                       # earliest day with room: urgent work first
        load[dt] += mins
        work_lists[dt].append({"task_id": t["id"], "title": t["title"], "minutes": mins,
                               "priority": t.get("priority", "medium")})

    # assemble
    plan_days = []
    for di, d in enumerate(days):
        items = sorted(d.items, key=lambda i: i["_start"])
        out = []
        for n, i in enumerate(items):
            item = {k: v for k, v in i.items() if not k.startswith("_")}
            item.update({"id": f"{di}.{n}", "start": to_hhmm(i["_start"]),
                         "end": to_hhmm(i["_end"]), "status": i.get("status")})
            out.append(item)
        plan_days.append({"date": d.date.isoformat(), "items": out,
                          "work_list": work_lists.get(d.date, [])})
    return {"start": start_date.isoformat(), "days": plan_days, "overflow": overflow}


def _task_sort_key(t):
    pri = {"high": 0, "medium": 1, "low": 2}.get(t.get("priority", "medium"), 1)
    dl = t.get("deadline") or "9999-12-31"
    return (dl, pri, t.get("id", 0))


# ─── reading a plan ─────────────────────────────────────────────────────────

def plan_day(plan, day):
    if not plan or "days" not in plan:
        return None
    iso = day.isoformat()
    return next((d for d in plan["days"] if d["date"] == iso), None)


def week_stats(plan):
    """Planned vs done minutes and blocks per area/routine, for reviews and coaching."""
    stats = defaultdict(lambda: {"planned": 0, "done": 0, "partial": 0, "skipped": 0, "minutes": 0})
    if not plan or "days" not in plan:
        return {}
    for d in plan["days"]:
        for i in d["items"]:
            if i["kind"] == "fixed" and i["area"] == "work":
                continue
            key = i["title"] if i["kind"] == "fixed" else i["area"]
            if i["kind"] in ("event", "task"):
                key = i["kind"]
            s = stats[key]
            s["planned"] += 1
            s["minutes"] += to_min(i["end"]) - to_min(i["start"])
            if i.get("status") in ("done", "partial", "skipped"):
                s[i["status"]] += 1
    return dict(stats)


def next_monday(today):
    return today + timedelta(days=(7 - today.weekday()) % 7 or 7)
