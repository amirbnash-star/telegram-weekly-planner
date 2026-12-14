"""Block nudges and tiny first steps (pure functions, no Telegram, no I/O, no Claude).

Nudges are not scheduled one by one. A job looks at the saved plan every few
seconds and asks due() what to send, so a re-plan or a restart can't leave stale
reminders behind. The ledger, saved per user, remembers what was already sent:

    {"sent": [key, …], "snooze": {key: {"until": iso, "title": …, "kind": …}}}

A block is identified by its day, start time and title (item ids are renumbered
by every re-plan).
"""

import re
import zlib
from datetime import date, datetime, timedelta

DEFAULT_LEAD = 5
MIN_LEAD, MAX_LEAD = 1, 60
SNOOZE_MINUTES = 10


# ─── settings (stored in the user's "life" settings) ─────────────────────────

def enabled(lf):
    """The user's choice, or the same as their briefs if they never chose."""
    on = lf.get("nudges_on")
    return bool(lf.get("briefs_on")) if on is None else bool(on)


def lead(lf):
    return lf.get("nudge_lead", DEFAULT_LEAD)


def parse_lead(text):
    n = int(text)
    if not MIN_LEAD <= n <= MAX_LEAD:
        raise ValueError
    return n


# ─── blocks ──────────────────────────────────────────────────────────────────

def key(iso, item):
    """Short and safe for callback data: '2026-12-14:1800:1a2b3c4d'."""
    crc = zlib.crc32(f"{item['kind']}|{item['title']}".encode())
    return f"{iso}:{item['start'].replace(':', '')}:{crc:08x}"


def find(days, k):
    """(iso, item) for a key, or (iso, None) if that block isn't in the plan any more."""
    iso = k.split(":", 1)[0]
    items = (days.get(iso) or {}).get("items", [])
    return iso, next((i for i in items if key(iso, i) == k), None)


def at(iso, hhmm):
    return datetime.fromisoformat(f"{iso}T{hhmm}")


def is_open(item):
    """Not marked done/partly/skipped, and not started from a button."""
    return not item.get("status") and not item.get("started")


def open_titles(item, tasks):
    """The side-project tasks on a block that still need doing."""
    todo = {t["title"] for t in tasks if not t.get("done")}
    return [title for title in item.get("tasks", []) if title in todo]


# ─── the ledger ──────────────────────────────────────────────────────────────

def clean_ledger(ledger, today):
    """Drop everything about past days."""
    iso = today.isoformat()
    return {"sent": [k for k in ledger.get("sent", []) if k[:10] >= iso],
            "snooze": {k: s for k, s in ledger.get("snooze", {}).items() if k[:10] >= iso}}


def due(days, ledger, now, lead_minutes, still_planned=lambda iso, item: True):
    """[(key, iso, item)] to send now. Updates the ledger as if they were sent."""
    out = []

    def send(k, iso, item):
        if k not in ledger["sent"]:
            ledger["sent"].append(k)
        out.append((k, iso, item))

    for k, s in list(ledger["snooze"].items()):
        if now < datetime.fromisoformat(s["until"]):
            continue
        del ledger["snooze"][k]
        iso, item = find(days, k)
        if item is None:    # a re-plan moved it: follow it if it's running now; a later one gets its own nudge
            item = next((i for i in (days.get(iso) or {}).get("items", [])
                         if (i["title"], i["kind"]) == (s["title"], s["kind"]) and is_open(i)
                         and at(iso, i["start"]) <= now), None)
        if item and is_open(item) and now < at(iso, item["end"]) and still_planned(iso, item):
            send(key(iso, item), iso, item)

    for d in (now.date(), now.date() + timedelta(days=1)):   # tomorrow: a block just after midnight
        iso = d.isoformat()
        for item in (days.get(iso) or {}).get("items", []):
            start, k = at(iso, item["start"]), key(iso, item)
            if (start - timedelta(minutes=lead_minutes) <= now < start and is_open(item)
                    and k not in ledger["sent"] and still_planned(iso, item)):
                send(k, iso, item)
    return out


def snooze(ledger, k, item, now):
    """Set the reminder. Returns when it comes back, or None if the block is over by then."""
    until = now.replace(second=0, microsecond=0) + timedelta(minutes=SNOOZE_MINUTES)
    if until >= at(k[:10], item["end"]):
        return None
    ledger["snooze"][k] = {"until": until.isoformat(), "title": item["title"], "kind": item["kind"]}
    return until


def still_planned(iso, item, tasks, events, lf):
    """False if what the block was for has since been finished, moved or removed without a re-plan."""
    if item.get("task_id"):
        t = next((t for t in tasks if t["id"] == item["task_id"]), None)
        if not t or t.get("done") or (t.get("day") or "") > iso:
            return False
        return not (t.get("day") == iso and t.get("time") and t["time"] != item["start"])
    if item["kind"] == "event":
        return any((e["date"], e["start"], e["title"]) == (iso, item["start"], item["title"]) for e in events)
    if item["kind"] == "fixed":
        return any((f["name"], f["start"]) == (item["title"], item["start"])
                   and date.fromisoformat(iso).weekday() in f["days"] for f in lf["fixed"])
    if item["kind"] == "area":
        return item["area"] in lf["areas"]
    return True


# ─── tiny first steps ────────────────────────────────────────────────────────
# About two minutes each. The first matching word in the title wins, then the area.

_MOVE = "Put your shoes on and stand by the door."
_BY_WORD = [
    (r"call|ring|phone", "Find the number and write one line on what you'll say."),
    (r"e-?mail|reply|message|text", "Open a new message and type only the subject or first line."),
    (r"write|draft|report|essay|paper|thesis|proposal|slides?|presentation",
     "Open the file and type one rough sentence. Bad is fine."),
    (r"read|study|revise|review", "Open it and read just the first paragraph."),
    (r"pay|bill|tax|invoice|form|budget|expenses", "Open the page or letter and look at the first line only."),
    (r"buy|order|shop|shopping|groceries", "Write down the first three things you need."),
    (r"book|appointment|schedule|arrange", "Open the booking page or find the number."),
    (r"clean|tidy|laundry|dishes|hoover|declutter|wash", "Pick up five things. Only five."),
    (r"cook|dinner|lunch|breakfast", "Take one ingredient out and put it on the counter."),
    (r"fix|repair|mend|build", "Put the thing and one tool in front of you."),
    (r"pack|packing", "Open the bag and put one thing in it."),
    (r"gym|run|walk|workout|yoga|football|swim|exercise", _MOVE),
    (r"code|landing page|app|website|bug|deploy", "Open the project and read the last thing you changed."),
    (r"morning routine", "Sit up and drink some water."),
    (r"wind down|bed|sleep", "Plug your phone in, away from the bed."),
]
_BY_AREA = {
    "exercise": _MOVE,
    "partner":  "Put your phone in another room and go and say hello.",
    "family":   "Put your phone away and ask someone one question.",
    "side":     "Open the project and read the last thing you did.",
    "downtime": "Put your phone down and sit somewhere comfy.",
    "work":     "Open the one file or tab you need. Close one you don't.",
    "event":    "Check where it is and grab what you need to take.",
    "routine":  "Stand up and do the first bit only.",
}
_DEFAULT_STEP = "Get out the one thing you need for it. Nothing else yet."
REST_STEP = "Stand up, stretch, drink some water."
ALL_STEPS = [s for _, s in _BY_WORD] + list(_BY_AREA.values()) + [_DEFAULT_STEP, REST_STEP]


def tiny_step(title, area=None):
    for words, step in _BY_WORD:
        if re.search(rf"\b(?:{words})\b", title, re.I):
            return step
    return _BY_AREA.get(area, _DEFAULT_STEP)
