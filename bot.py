#!/usr/bin/env python3
"""
Telegram Weekly Planner Bot — Multi-user
- Every user who sends /start gets their own private task list, schedule, and config
- Share the bot username with anyone — their data is fully separate
- Every Sunday at 8 PM each registered user gets their own suggested schedule
"""

import heapq
import json
import os
import tempfile
import logging
from collections import defaultdict
from datetime import datetime, timedelta, time as dtime
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    CallbackQueryHandler, filters, ContextTypes,
)

# ─── CONFIGURATION ────────────────────────────────────────────────────────────
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")  # set BOT_TOKEN in your environment; never commit it
DATA_DIR  = "data"

DEFAULT_CONFIG = {
    "work_start_hour":     6,
    "active_hours":       20,
    "work_block_minutes": 150,
    "break_minutes":       30,
    "sleep_hours":          4,
    "sunday_notify_hour":  20,
    "work_day_nums":    [1, 2, 3],  # 0=Mon … 6=Sun
}

PRIORITY_ORDER = {"high": 0, "medium": 1, "low": 2}
PRIORITY_EMOJI = {"high": "🔴", "medium": "🟡", "low": "🟢"}

CATEGORIES = {
    "deep":     {"emoji": "💼", "label": "Deep Work",   "weight": 3},
    "review":   {"emoji": "📋", "label": "Review",      "weight": 2},
    "planning": {"emoji": "🗂️", "label": "Planning",    "weight": 2},
    "calls":    {"emoji": "📞", "label": "Calls",       "weight": 1},
    "admin":    {"emoji": "📧", "label": "Admin/Email", "weight": 1},
}

DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
DAY_MAP   = {
    "mon": 0, "monday": 0, "tue": 1, "tuesday": 1,
    "wed": 2, "wednesday": 2, "thu": 3, "thursday": 3,
    "fri": 4, "friday": 4, "sat": 5, "saturday": 5,
    "sun": 6, "sunday": 6,
}
# ──────────────────────────────────────────────────────────────────────────────

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


# ─── PERSISTENCE ──────────────────────────────────────────────────────────────

def _path(user_id, name):
    os.makedirs(DATA_DIR, exist_ok=True)
    return os.path.join(DATA_DIR, f"{name}_{user_id}.json")

def _users_path():
    os.makedirs(DATA_DIR, exist_ok=True)
    return os.path.join(DATA_DIR, "users.json")

def _atomic_write(path, data, **kwargs):
    """Write JSON atomically — temp file then rename so a crash never corrupts the target."""
    dir_ = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=dir_, suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, **kwargs)
        os.replace(tmp, path)
    except Exception:
        os.unlink(tmp)
        raise

def register_user(user_id):
    path  = _users_path()
    users = json.load(open(path)) if os.path.exists(path) else []
    if user_id not in users:
        users.append(user_id)
        _atomic_write(path, users)

def get_all_users():
    path = _users_path()
    return json.load(open(path)) if os.path.exists(path) else []

def is_new_user(user_id):
    return not os.path.exists(_path(user_id, "config"))

def load_config(user_id):
    path = _path(user_id, "config")
    base = json.load(open(path)) if os.path.exists(path) else {}
    return {**DEFAULT_CONFIG, **base}

def save_config(user_id, cfg):
    _atomic_write(_path(user_id, "config"), cfg, indent=2)

def load_tasks(user_id):
    path = _path(user_id, "tasks")
    return json.load(open(path)) if os.path.exists(path) else []

def save_tasks(user_id, tasks):
    _atomic_write(_path(user_id, "tasks"), tasks, indent=2, ensure_ascii=False)

def load_schedule(user_id):
    path = _path(user_id, "schedule")
    return json.load(open(path)) if os.path.exists(path) else {}

def save_schedule(user_id, schedule):
    _atomic_write(_path(user_id, "schedule"), schedule, indent=2, ensure_ascii=False)

def load_events(user_id):
    path = _path(user_id, "events")
    return json.load(open(path)) if os.path.exists(path) else []

def save_events(user_id, events):
    _atomic_write(_path(user_id, "events"), events, indent=2, ensure_ascii=False)


# ─── HELPERS ──────────────────────────────────────────────────────────────────

def fmt_duration(minutes):
    if minutes < 60:
        return f"{minutes} min"
    h, m = divmod(minutes, 60)
    return f"{h}h" if m == 0 else f"{h}h {m}min"


def parse_event_date(s):
    """'mon'/'tue'/… → next occurrence; 'YYYY-MM-DD' → exact date."""
    s = s.lower()
    if s in DAY_MAP:
        today      = datetime.now().date()
        target_dow = DAY_MAP[s]
        delta      = (target_dow - today.weekday()) % 7
        return today + timedelta(days=delta)
    return datetime.strptime(s, "%Y-%m-%d").date()


def free_windows(day_date, work_start_dt, work_end_dt, day_events):
    """Return (start, end) datetime pairs not blocked by events, within the work window."""
    anchors = []
    for ev in day_events:
        ev_s = datetime.combine(day_date, dtime(*map(int, ev["start"].split(":"))))
        ev_e = datetime.combine(day_date, dtime(*map(int, ev["end"].split(":"))))
        if ev_e > work_start_dt and ev_s < work_end_dt:
            anchors.append((max(ev_s, work_start_dt), min(ev_e, work_end_dt)))
    anchors.sort()
    windows, cursor = [], work_start_dt
    for ev_s, ev_e in anchors:
        if ev_s > cursor:
            windows.append((cursor, ev_s))
        cursor = max(cursor, ev_e)
    if cursor < work_end_dt:
        windows.append((cursor, work_end_dt))
    return windows


def fill_window(win_start, win_end, block_min, break_min, queue):
    """Fill a time window with work+break blocks, consuming tasks from queue in-place."""
    blocks    = []
    current   = win_start
    remaining = int((win_end - win_start).total_seconds() // 60)
    while remaining > 0:
        work_dur  = min(block_min, remaining)
        block_end = current + timedelta(minutes=work_dur)
        labels, time_left, i = [], work_dur, 0
        while time_left > 0 and i < len(queue):
            item     = queue[i]
            consumed = min(item["left"], time_left)
            label    = item["task"]["title"]
            if label not in labels:
                labels.append(label)
            item["left"] -= consumed
            time_left    -= consumed
            if item["left"] <= 0:
                queue.pop(i)
            else:
                i += 1
        blocks.append({
            "type": "work", "start": current.strftime("%H:%M"),
            "end": block_end.strftime("%H:%M"),
            "tasks": labels or ["Free block"],
        })
        current   = block_end
        remaining -= work_dur
        if remaining > 0:
            actual_break = min(break_min, remaining)
            break_end    = current + timedelta(minutes=actual_break)
            blocks.append({
                "type": "break", "start": current.strftime("%H:%M"),
                "end": break_end.strftime("%H:%M"), "tasks": [],
            })
            current   = break_end
            remaining -= actual_break
    return blocks


def urgency_score(task):
    """0 = overdue, 1 = ≤3 days, 2 = ≤7 days, 3 = ≤14 days, 4 = future, 10 = no deadline."""
    dl = task.get("deadline")
    if not dl:
        return 10
    today = datetime.now().date()
    try:
        deadline = datetime.strptime(dl, "%Y-%m-%d").date()
    except ValueError:
        return 10
    days_left = (deadline - today).days
    if days_left < 0:
        return 0
    if days_left <= 3:
        return 1
    if days_left <= 7:
        return 2
    if days_left <= 14:
        return 3
    return 4


def topo_sort_tasks(tasks):
    """Topological sort respecting depends_on, with urgency+priority as tie-breaker."""
    id_to_task = {t["id"]: t for t in tasks}
    task_ids   = set(id_to_task)
    in_degree  = {t["id"]: 0 for t in tasks}
    adj        = defaultdict(list)
    for t in tasks:
        for dep_id in t.get("depends_on", []):
            if dep_id in task_ids:
                in_degree[t["id"]] += 1
                adj[dep_id].append(t["id"])

    heap = [
        (urgency_score(t), PRIORITY_ORDER.get(t.get("priority", "medium"), 1), t["id"])
        for t in tasks if in_degree[t["id"]] == 0
    ]
    heapq.heapify(heap)

    result = []
    while heap:
        _, _, tid = heapq.heappop(heap)
        task = id_to_task[tid]
        result.append(task)
        for dep_id in adj[tid]:
            in_degree[dep_id] -= 1
            if in_degree[dep_id] == 0:
                t2 = id_to_task[dep_id]
                heapq.heappush(heap, (
                    urgency_score(t2),
                    PRIORITY_ORDER.get(t2.get("priority", "medium"), 1),
                    dep_id,
                ))

    seen = {t["id"] for t in result}
    result.extend(t for t in tasks if t["id"] not in seen)
    return result


def smart_order(tasks):
    """
    Group tasks by category, then interleave: 2 heavy blocks → 1 light block → repeat.
    Within each category: high priority first, then longest first.
    """
    groups = defaultdict(list)
    for t in tasks:
        groups[t.get("category", "deep")].append(t)
    for cat in groups:
        groups[cat].sort(key=lambda t: (
            PRIORITY_ORDER.get(t.get("priority", "medium"), 1),
            -t.get("duration_minutes", 90),
        ))
    heavy = sorted(
        [(c, ts) for c, ts in groups.items() if CATEGORIES.get(c, {}).get("weight", 2) >= 2],
        key=lambda x: -CATEGORIES.get(x[0], {}).get("weight", 2),
    )
    light = [(c, ts) for c, ts in groups.items() if CATEGORIES.get(c, {}).get("weight", 2) < 2]

    ordered, hi, li, streak = [], 0, 0, 0
    while hi < len(heavy) or li < len(light):
        if hi < len(heavy) and streak < 2:
            ordered.extend(heavy[hi][1]); hi += 1; streak += 1
        elif li < len(light):
            ordered.extend(light[li][1]); li += 1; streak = 0
        else:
            ordered.extend(heavy[hi][1]); hi += 1
    return ordered


# ─── SCHEDULE GENERATOR ───────────────────────────────────────────────────────

def generate_weekly_schedule(user_id):
    cfg     = load_config(user_id)
    tasks   = load_tasks(user_id)
    events  = load_events(user_id)
    pending = [t for t in tasks if not t.get("done")]

    today          = datetime.now().date()
    days_to_monday = (7 - today.weekday()) % 7 or 7
    next_monday    = today + timedelta(days=days_to_monday)

    day_nums  = sorted(cfg.get("work_day_nums", [1, 2, 3]))
    work_days = [(DAY_NAMES[d], next_monday + timedelta(days=d)) for d in day_nums]

    active_min = cfg["active_hours"] * 60
    block_min  = cfg["work_block_minutes"]
    break_min  = cfg["break_minutes"]
    sleep_h    = cfg["sleep_hours"]

    num_days  = len(work_days)
    day_tasks = [[] for _ in range(num_days)]

    # Seed each day's total with event time so the task distributor avoids over-filling
    day_totals = []
    for _, day_date in work_days:
        ws = datetime.combine(day_date, dtime(cfg["work_start_hour"], 0))
        we = ws + timedelta(minutes=active_min)
        ev_mins = 0
        for ev in events:
            if ev["date"] != day_date.strftime("%Y-%m-%d"):
                continue
            ev_s = datetime.combine(day_date, dtime(*map(int, ev["start"].split(":"))))
            ev_e = datetime.combine(day_date, dtime(*map(int, ev["end"].split(":"))))
            ev_mins += max(0, int((min(ev_e, we) - max(ev_s, ws)).total_seconds() // 60))
        day_totals.append(ev_mins)

    pending  = topo_sort_tasks(pending)
    day_cats = [defaultdict(int) for _ in range(num_days)]
    for task in pending:
        dur  = task.get("duration_minutes", 90)
        cat  = task.get("category", "deep")
        best = min(range(num_days), key=lambda i: (day_totals[i], day_cats[i][cat]))
        day_tasks[best].append(task)
        day_totals[best] += dur
        day_cats[best][cat] += 1

    schedule       = {}
    overflow_mins  = 0
    overflow_tasks = []

    for (day_name, day_date), tasks_today in zip(work_days, day_tasks):
        date_str   = day_date.strftime("%Y-%m-%d")
        day_events = sorted([e for e in events if e["date"] == date_str], key=lambda e: e["start"])

        work_start_dt = datetime.combine(day_date, dtime(cfg["work_start_hour"], 0))
        work_end_dt   = work_start_dt + timedelta(minutes=active_min)

        queue  = [{"task": t, "left": t.get("duration_minutes", 90)} for t in smart_order(tasks_today)]
        blocks = []

        for win_start, win_end in free_windows(day_date, work_start_dt, work_end_dt, day_events):
            blocks.extend(fill_window(win_start, win_end, block_min, break_min, queue))

        for ev in day_events:
            blocks.append({
                "type": "event", "start": ev["start"], "end": ev["end"], "title": ev["title"],
            })

        blocks.sort(key=lambda b: b["start"])

        for item in queue:
            overflow_mins += item["left"]
            if item["task"]["title"] not in overflow_tasks:
                overflow_tasks.append(item["task"]["title"])

        sleep_end = work_end_dt + timedelta(hours=sleep_h)
        blocks.append({
            "type": "sleep", "start": work_end_dt.strftime("%H:%M"),
            "end": sleep_end.strftime("%H:%M"),
        })
        schedule[day_name] = {"date": date_str, "blocks": blocks}

    schedule["_overflow"] = {"tasks": overflow_tasks, "minutes": overflow_mins}
    return schedule


def _fmt_block(b):
    if b["type"] == "work":
        return f"`{b['start']}–{b['end']}`  {' · '.join(b['tasks'])}"
    if b["type"] == "event":
        return f"📌 `{b['start']}–{b['end']}`  {b['title']}"
    return None


def format_schedule(schedule, user_id):
    lines = ["📅 *Next Week*\n"]
    for day, data in schedule.items():
        if day.startswith("_"):
            continue
        date_obj = datetime.strptime(data["date"], "%Y-%m-%d")
        lines.append(f"*{date_obj.strftime('%a  %-d %b')}*")
        for b in data["blocks"]:
            line = _fmt_block(b)
            if line:
                lines.append(line)
        lines.append("")
    return "\n".join(lines).rstrip()


# ─── KEYBOARDS ────────────────────────────────────────────────────────────────

def confirm_keyboard():
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Confirm Schedule",  callback_data="confirm"),
        InlineKeyboardButton("✏️ Edit Tasks First", callback_data="edit"),
    ]])

def review_keyboard(pending, done_ids):
    rows = []
    for t in pending:
        tick  = "✅" if t["id"] in done_ids else "⬜"
        label = f"{tick} {t['title']}"
        if len(label) > 60:
            label = label[:57] + "…"
        rows.append([InlineKeyboardButton(label, callback_data=f"rv:{t['id']}")])
    rows.append([
        InlineKeyboardButton("Confirm →", callback_data="rv_confirm"),
        InlineKeyboardButton("Cancel",    callback_data="rv_cancel"),
    ])
    return InlineKeyboardMarkup(rows)

def priority_keyboard(task_id):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("🔴 High",   callback_data=f"pri:{task_id}:high"),
        InlineKeyboardButton("🟡 Medium", callback_data=f"pri:{task_id}:medium"),
        InlineKeyboardButton("🟢 Low",    callback_data=f"pri:{task_id}:low"),
    ]])

def duration_keyboard(task_id):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("30 min", callback_data=f"dur:{task_id}:30"),
        InlineKeyboardButton("1 h",    callback_data=f"dur:{task_id}:60"),
        InlineKeyboardButton("2 h",    callback_data=f"dur:{task_id}:120"),
        InlineKeyboardButton("3 h+",   callback_data=f"dur:{task_id}:180"),
    ]])

def category_keyboard(task_id):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("💼 Deep Work",  callback_data=f"cat:{task_id}:deep"),
            InlineKeyboardButton("📋 Review",      callback_data=f"cat:{task_id}:review"),
            InlineKeyboardButton("🗂️ Planning",    callback_data=f"cat:{task_id}:planning"),
        ],
        [
            InlineKeyboardButton("📞 Calls",       callback_data=f"cat:{task_id}:calls"),
            InlineKeyboardButton("📧 Admin/Email", callback_data=f"cat:{task_id}:admin"),
        ],
    ])


# ─── ONBOARDING KEYBOARDS ─────────────────────────────────────────────────────

def ob_days_keyboard(selected):
    day_abbr = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    btns = [
        InlineKeyboardButton(
            f"{'✅' if i in selected else '⬜'} {name}",
            callback_data=f"ob_day:{i}",
        )
        for i, name in enumerate(day_abbr)
    ]
    return InlineKeyboardMarkup([btns[0:3], btns[3:6], btns[6:],
        [InlineKeyboardButton("Confirm days →", callback_data="ob_day_done")]])

OB_QUESTIONS = {
    "start_hour":  "⏰ What hour does your day start?\n_Type a number 0–23, e.g. `6` for 6:00 AM_",
    "end_hour":    "🌙 What hour does your day end?\n_Type a number 0–23, e.g. `2` for 2:00 AM next day_",
    "block_mins":  "📦 How long should each work block be?\n_Type in minutes, e.g. `150` for 2.5 h_",
    "break_mins":  "☕ How long should breaks be between blocks?\n_Type in minutes, e.g. `30`_",
    "sleep_hours": "😴 How many hours of sleep do you need?\n_Type a number, e.g. `4`_",
}


# ─── HANDLERS ─────────────────────────────────────────────────────────────────

HELP_TEXT = (
    "👋 *Weekly Planner Bot*\n\n"
    "Just *send any message* to add a task — I'll ask for priority, duration, and type after.\n\n"
    "Commands:\n"
    "/list — View all tasks (with deadlines & blocked status)\n"
    "/priority `<number> <level>` — Change task priority\n"
    "/duration `<number> <minutes>` — Change task duration\n"
    "/category `<number> <type>` — Change task category\n"
    "/deadline `<number> <YYYY-MM-DD>` — Set a deadline (or `clear`)\n"
    "/depends `<number> <other>` — Schedule task after another task\n"
    "/undepends `<number> <other>` — Remove a dependency\n"
    "/done `<number>` — Mark a task complete\n"
    "/delete `<number>` — Remove a task\n"
    "/clear — Remove all completed tasks\n"
    "/schedule — Preview next week's plan\n"
    "/endweek — End-of-week review: tick off what's done, carry over the rest\n"
    "/event `<day> <HH:MM> <HH:MM> <title>` — Pin a fixed event to the schedule\n"
    "/events — List upcoming fixed events\n"
    "/delevent `<number>` — Remove a fixed event\n"
    "/setup — View your weekly template\n\n"
    "Every *Sunday at 8 PM* I'll suggest next week's schedule automatically."
)

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    if is_new_user(user_id):
        context.user_data["ob"] = {"work_day_nums": [1, 2, 3]}
        await update.message.reply_text(
            "👋 Welcome to *Weekly Planner Bot*!\n\n"
            "Let's set up your personal work template in a few taps.\n\n"
            "*Which days do you work?*\n_(tap to toggle on/off, then confirm)_",
            parse_mode="Markdown",
            reply_markup=ob_days_keyboard(set([1, 2, 3])),
        )
    else:
        await update.message.reply_text(HELP_TEXT, parse_mode="Markdown")


async def cmd_setup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id  = update.effective_user.id
    register_user(user_id)
    cfg      = load_config(user_id)
    day_nums = cfg.get("work_day_nums", [1, 2, 3])
    work_str = "  ·  ".join(DAY_NAMES[d] for d in sorted(day_nums))
    rest_str = "  ·  ".join(DAY_NAMES[d] for d in range(7) if d not in day_nums)
    await update.message.reply_text(
        "⚙️ *Your Weekly Template*\n\n"
        f"• Work days:      `{work_str}`\n"
        f"• Rest days:      `{rest_str}`\n"
        f"• Work start:     `{cfg['work_start_hour']}:00`\n"
        f"• Active window:  `{cfg['active_hours']} h/day`\n"
        f"• Work block:     `{fmt_duration(cfg['work_block_minutes'])}`\n"
        f"• Break length:   `{fmt_duration(cfg['break_minutes'])}`\n"
        f"• Sleep block:    `{cfg['sleep_hours']} h`\n\n"
        "To change a setting:\n"
        "`/set days tue,wed,thu`\n"
        "`/set work_start 6`  ·  `/set active 20`\n"
        "`/set block 150`  ·  `/set break 30`  ·  `/set sleep 4`",
        parse_mode="Markdown",
    )


async def cmd_set(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    key_map = {
        "work_start": "work_start_hour",
        "active":     "active_hours",
        "block":      "work_block_minutes",
        "break":      "break_minutes",
        "sleep":      "sleep_hours",
    }
    if len(context.args) != 2:
        await update.message.reply_text(
            "Usage: `/set <key> <value>`\nKeys: `days`, `work_start`, `active`, `block`, `break`, `sleep`",
            parse_mode="Markdown",
        )
        return

    key = context.args[0]
    cfg = load_config(user_id)

    if key == "days":
        names   = [n.strip().lower() for n in context.args[1].split(",")]
        unknown = [n for n in names if n not in DAY_MAP]
        if unknown:
            await update.message.reply_text(f"Unknown day(s): {', '.join(unknown)}\nUse: mon, tue, wed, thu, fri, sat, sun")
            return
        day_nums = sorted(set(DAY_MAP[n] for n in names))
        cfg["work_day_nums"] = day_nums
        save_config(user_id, cfg)
        work_str = "  ·  ".join(DAY_NAMES[d] for d in day_nums)
        rest_str = "  ·  ".join(DAY_NAMES[d] for d in range(7) if d not in day_nums)
        await update.message.reply_text(
            f"✅ Work days updated.\n\n💼 Work: `{work_str}`\n🌿 Rest: `{rest_str}`",
            parse_mode="Markdown",
        )
        return

    if key not in key_map:
        await update.message.reply_text(
            "Unknown key. Options: `days`, `work_start`, `active`, `block`, `break`, `sleep`",
            parse_mode="Markdown",
        )
        return
    try:
        val = int(context.args[1])
    except ValueError:
        await update.message.reply_text("Value must be a whole number.")
        return
    cfg[key_map[key]] = val
    save_config(user_id, cfg)
    await update.message.reply_text(f"✅ `{key}` updated to `{val}`.", parse_mode="Markdown")


async def cmd_add(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: /add Review client proposal")
        return
    await _add_task(update, " ".join(context.args))


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ob = context.user_data.get("ob", {})
    if ob.get("step") in OB_QUESTIONS:
        await handle_onboarding_input(update, context)
    else:
        await _add_task(update, update.message.text.strip())


async def handle_onboarding_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    ob      = context.user_data["ob"]
    step    = ob["step"]
    text    = update.message.text.strip()

    try:
        val = int(text)
    except ValueError:
        await update.message.reply_text("Please type a number.")
        return

    # Validate and store
    if step == "start_hour":
        if not 0 <= val <= 23:
            await update.message.reply_text("Enter an hour between 0 and 23.")
            return
        ob["work_start_hour"] = val
        ob["step"] = "end_hour"

    elif step == "end_hour":
        if not 0 <= val <= 23:
            await update.message.reply_text("Enter an hour between 0 and 23.")
            return
        # Active hours = difference going forward in the day (handles midnight crossing)
        active = (val - ob["work_start_hour"]) % 24
        if active == 0:
            await update.message.reply_text("End time can't be the same as start time.")
            return
        ob["active_hours"] = active
        ob["end_hour"]     = val
        ob["step"] = "block_mins"

    elif step == "block_mins":
        if val <= 0:
            await update.message.reply_text("Enter a number greater than 0.")
            return
        ob["work_block_minutes"] = val
        ob["step"] = "break_mins"

    elif step == "break_mins":
        if val <= 0:
            await update.message.reply_text("Enter a number greater than 0.")
            return
        ob["break_minutes"] = val
        ob["step"] = "sleep_hours"

    elif step == "sleep_hours":
        if val <= 0:
            await update.message.reply_text("Enter a number greater than 0.")
            return
        ob["sleep_hours"] = val
        ob.pop("step")

        # Save completed config
        cfg = {**DEFAULT_CONFIG, **{k: v for k, v in ob.items() if k != "end_hour"}}
        save_config(user_id, cfg)

        days     = ob.get("work_day_nums", [1, 2, 3])
        day_str  = "  ·  ".join(DAY_NAMES[d] for d in sorted(days))
        rest_str = "  ·  ".join(DAY_NAMES[d] for d in range(7) if d not in days)
        end_h    = ob.get("end_hour", (cfg["work_start_hour"] + cfg["active_hours"]) % 24)
        await update.message.reply_text(
            "🎉 *You're all set! Here's your template:*\n\n"
            f"💼 Work days:     `{day_str}`\n"
            f"🌿 Rest days:     `{rest_str}`\n"
            f"⏰ Day window:    `{cfg['work_start_hour']}:00 → {end_h}:00`  _{cfg['active_hours']} h_\n"
            f"📦 Work block:    `{fmt_duration(cfg['work_block_minutes'])}`\n"
            f"☕ Break:         `{fmt_duration(cfg['break_minutes'])}`\n"
            f"😴 Sleep:         `{cfg['sleep_hours']} h`\n\n"
            "Now just *send me any message* to start adding tasks!\n"
            "Use /setup to review or /set to tweak any setting.",
            parse_mode="Markdown",
        )
        return

    # Ask the next question
    await update.message.reply_text(OB_QUESTIONS[ob["step"]], parse_mode="Markdown")


async def _add_task(update: Update, title: str):
    user_id = update.effective_user.id
    register_user(user_id)
    tasks   = load_tasks(user_id)
    task_id = max((t["id"] for t in tasks), default=0) + 1
    tasks.append({
        "id": task_id, "title": title, "done": False,
        "priority": "medium", "duration_minutes": 90,
        "category": "deep", "created": datetime.now().isoformat(),
        "deadline": None, "depends_on": [],
    })
    save_tasks(user_id, tasks)
    await update.message.reply_text(
        f"✅ *{title}* added!\n\nWhat's the priority?",
        parse_mode="Markdown",
        reply_markup=priority_keyboard(task_id),
    )


async def cmd_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id    = update.effective_user.id
    register_user(user_id)
    tasks      = load_tasks(user_id)
    if not tasks:
        await update.message.reply_text("No tasks yet — just send me a message to add one!")
        return
    today      = datetime.now().date()
    pending_ids = {t["id"] for t in tasks if not t.get("done")}
    id_to_title = {t["id"]: t["title"] for t in tasks}
    lines = ["📋 *Your Tasks:*\n"]
    for i, t in enumerate(tasks, 1):
        status  = "✅" if t["done"] else "⬜"
        pri     = PRIORITY_EMOJI.get(t.get("priority", "medium"), "🟡")
        cat     = CATEGORIES.get(t.get("category", "deep"), {}).get("emoji", "💼")
        dur_str = fmt_duration(t.get("duration_minutes", 90))
        line    = f"{status} {i}. {pri} {cat} {t['title']}  _{dur_str}_"

        dl = t.get("deadline")
        if dl:
            try:
                dl_date   = datetime.strptime(dl, "%Y-%m-%d").date()
                days_left = (dl_date - today).days
                if days_left < 0:
                    line += f"  ⚠️ *overdue* ({dl})"
                elif days_left <= 7:
                    line += f"  🔥 *due in {days_left}d* ({dl})"
                else:
                    line += f"  📅 {dl}"
            except ValueError:
                pass

        if not t.get("done"):
            waiting = [id_to_title[d] for d in t.get("depends_on", []) if d in pending_ids]
            if waiting:
                line += f"\n    🔒 _waiting for: {', '.join(waiting)}_"

        lines.append(line)

    text = "\n".join(lines)
    if len(text) <= 4096:
        await update.message.reply_text(text, parse_mode="Markdown")
        return
    # Split into chunks that fit
    chunk, chunk_len = [], 0
    for line in lines:
        if chunk_len + len(line) + 1 > 4096:
            await update.message.reply_text("\n".join(chunk), parse_mode="Markdown")
            chunk, chunk_len = [], 0
        chunk.append(line)
        chunk_len += len(line) + 1
    if chunk:
        await update.message.reply_text("\n".join(chunk), parse_mode="Markdown")


async def cmd_category(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    valid   = list(CATEGORIES.keys())
    if len(context.args) != 2 or context.args[1].lower() not in valid:
        opts = "  ".join(f"`{k}`" for k in valid)
        await update.message.reply_text(f"Usage: /category 2 deep\nOptions: {opts}", parse_mode="Markdown")
        return
    try:
        idx   = int(context.args[0]) - 1
        cat   = context.args[1].lower()
        tasks = load_tasks(user_id)
        tasks[idx]["category"] = cat
        save_tasks(user_id, tasks)
        info  = CATEGORIES[cat]
        await update.message.reply_text(
            f"{info['emoji']} *{tasks[idx]['title']}* → {info['label']}", parse_mode="Markdown"
        )
    except (ValueError, IndexError):
        await update.message.reply_text("⚠️ Invalid task number. Use /list to see numbers.")


async def cmd_priority(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    if len(context.args) != 2:
        await update.message.reply_text("Usage: /priority 2 high  (levels: high, medium, low)")
        return
    level = context.args[1].lower()
    if level not in PRIORITY_ORDER:
        await update.message.reply_text("Priority must be: high, medium, or low")
        return
    try:
        idx   = int(context.args[0]) - 1
        tasks = load_tasks(user_id)
        tasks[idx]["priority"] = level
        save_tasks(user_id, tasks)
        await update.message.reply_text(
            f"{PRIORITY_EMOJI[level]} *{tasks[idx]['title']}* → {level.capitalize()}", parse_mode="Markdown"
        )
    except (ValueError, IndexError):
        await update.message.reply_text("⚠️ Invalid task number. Use /list to see numbers.")


async def cmd_duration(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    if len(context.args) != 2:
        await update.message.reply_text("Usage: /duration 2 90  (minutes)")
        return
    try:
        idx     = int(context.args[0]) - 1
        minutes = int(context.args[1])
        if minutes <= 0:
            await update.message.reply_text("Duration must be greater than 0.")
            return
        tasks = load_tasks(user_id)
        tasks[idx]["duration_minutes"] = minutes
        save_tasks(user_id, tasks)
        await update.message.reply_text(
            f"⏱️ *{tasks[idx]['title']}* → {fmt_duration(minutes)}", parse_mode="Markdown"
        )
    except (ValueError, IndexError):
        await update.message.reply_text("⚠️ Invalid task number. Use /list to see numbers.")


async def cmd_done(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    if not context.args:
        await update.message.reply_text("Usage: /done 2")
        return
    try:
        idx   = int(context.args[0]) - 1
        tasks = load_tasks(user_id)
        tasks[idx]["done"] = True
        save_tasks(user_id, tasks)
        await update.message.reply_text(f"✅ Marked task {idx + 1} as done!")
    except (ValueError, IndexError):
        await update.message.reply_text("⚠️ Invalid task number. Use /list to see numbers.")


async def cmd_delete(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    if not context.args:
        await update.message.reply_text("Usage: /delete 3")
        return
    try:
        idx     = int(context.args[0]) - 1
        tasks   = load_tasks(user_id)
        removed = tasks.pop(idx)
        dead_id = removed["id"]
        for t in tasks:
            if dead_id in t.get("depends_on", []):
                t["depends_on"].remove(dead_id)
        save_tasks(user_id, tasks)
        await update.message.reply_text(f"🗑️ Deleted: *{removed['title']}*", parse_mode="Markdown")
    except (ValueError, IndexError):
        await update.message.reply_text("⚠️ Invalid task number.")


async def cmd_clear(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    tasks   = [t for t in load_tasks(user_id) if not t["done"]]
    save_tasks(user_id, tasks)
    await update.message.reply_text("🧹 All completed tasks cleared!")


async def cmd_deadline(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    if len(context.args) != 2:
        await update.message.reply_text(
            "Usage: `/deadline 2 2026-05-15` or `/deadline 2 clear`",
            parse_mode="Markdown",
        )
        return
    try:
        idx   = int(context.args[0]) - 1
        tasks = load_tasks(user_id)
        task  = tasks[idx]
    except (ValueError, IndexError):
        await update.message.reply_text("⚠️ Invalid task number. Use /list to see numbers.")
        return

    val = context.args[1].lower()
    if val == "clear":
        task["deadline"] = None
        save_tasks(user_id, tasks)
        await update.message.reply_text(f"📅 Deadline cleared for *{task['title']}*.", parse_mode="Markdown")
        return

    try:
        datetime.strptime(val, "%Y-%m-%d")
    except ValueError:
        await update.message.reply_text("Invalid date format. Use `YYYY-MM-DD`, e.g. `2026-05-15`.", parse_mode="Markdown")
        return

    task["deadline"] = val
    save_tasks(user_id, tasks)
    score     = urgency_score(task)
    indicator = {0: "⚠️", 1: "🔥", 2: "🔥", 3: "📅", 4: "📅"}.get(score, "📅")
    await update.message.reply_text(
        f"{indicator} Deadline set: *{task['title']}* → `{val}`", parse_mode="Markdown"
    )


async def cmd_depends(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    if len(context.args) != 2:
        await update.message.reply_text(
            "Usage: `/depends 2 1`  _(task 2 is scheduled after task 1)_",
            parse_mode="Markdown",
        )
        return
    try:
        tasks  = load_tasks(user_id)
        task_a = tasks[int(context.args[0]) - 1]
        task_b = tasks[int(context.args[1]) - 1]
    except (ValueError, IndexError):
        await update.message.reply_text("⚠️ Invalid task number. Use /list to see numbers.")
        return
    if task_b["id"] == task_a["id"]:
        await update.message.reply_text("A task can't depend on itself.")
        return
    deps = task_a.setdefault("depends_on", [])
    if task_b["id"] not in deps:
        deps.append(task_b["id"])
    save_tasks(user_id, tasks)
    await update.message.reply_text(
        f"🔗 *{task_a['title']}* will be scheduled after *{task_b['title']}*.",
        parse_mode="Markdown",
    )


async def cmd_undepends(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    if len(context.args) != 2:
        await update.message.reply_text("Usage: `/undepends 2 1`", parse_mode="Markdown")
        return
    try:
        tasks  = load_tasks(user_id)
        task_a = tasks[int(context.args[0]) - 1]
        task_b = tasks[int(context.args[1]) - 1]
    except (ValueError, IndexError):
        await update.message.reply_text("⚠️ Invalid task number. Use /list to see numbers.")
        return
    deps = task_a.get("depends_on", [])
    if task_b["id"] in deps:
        deps.remove(task_b["id"])
    save_tasks(user_id, tasks)
    await update.message.reply_text(
        f"🔓 *{task_a['title']}* is no longer waiting for *{task_b['title']}*.",
        parse_mode="Markdown",
    )


async def cmd_event(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    if len(context.args) < 4:
        await update.message.reply_text(
            "Usage: `/event <day> <HH:MM> <HH:MM> <title>`\n"
            "Example: `/event tue 14:00 15:30 Dad's appointment`\n"
            "Day: `mon tue wed thu fri sat sun` or `YYYY-MM-DD`",
            parse_mode="Markdown",
        )
        return
    try:
        event_date = parse_event_date(context.args[0])
    except ValueError:
        await update.message.reply_text("Invalid date. Use a day name or `YYYY-MM-DD`.", parse_mode="Markdown")
        return
    try:
        datetime.strptime(context.args[1], "%H:%M")
        datetime.strptime(context.args[2], "%H:%M")
    except ValueError:
        await update.message.reply_text("Invalid time. Use `HH:MM`, e.g. `14:00`.", parse_mode="Markdown")
        return
    start_str, end_str = context.args[1], context.args[2]
    if end_str <= start_str:
        await update.message.reply_text("End time must be after start time.")
        return
    title  = " ".join(context.args[3:])
    events = load_events(user_id)
    ev_id  = max((e["id"] for e in events), default=0) + 1
    events.append({"id": ev_id, "title": title,
                   "date": event_date.strftime("%Y-%m-%d"),
                   "start": start_str, "end": end_str})
    save_events(user_id, events)
    await update.message.reply_text(
        f"📌 *{title}*\n{event_date.strftime('%a %-d %b')}  ·  {start_str}–{end_str}",
        parse_mode="Markdown",
    )


async def cmd_events(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id  = update.effective_user.id
    register_user(user_id)
    today    = datetime.now().date()
    upcoming = sorted(
        [e for e in load_events(user_id)
         if datetime.strptime(e["date"], "%Y-%m-%d").date() >= today],
        key=lambda e: (e["date"], e["start"]),
    )
    if not upcoming:
        await update.message.reply_text("No upcoming events. Add one with `/event`.", parse_mode="Markdown")
        return
    lines = ["📌 *Upcoming Events:*\n"]
    for i, e in enumerate(upcoming, 1):
        d = datetime.strptime(e["date"], "%Y-%m-%d")
        lines.append(f"{i}. *{e['title']}*\n   {d.strftime('%a %-d %b')}  ·  {e['start']}–{e['end']}")
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_delevent(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    if not context.args:
        await update.message.reply_text("Usage: `/delevent 2`", parse_mode="Markdown")
        return
    today = datetime.now().date()
    try:
        n        = int(context.args[0])
        events   = load_events(user_id)
        upcoming = sorted(
            [e for e in events if datetime.strptime(e["date"], "%Y-%m-%d").date() >= today],
            key=lambda e: (e["date"], e["start"]),
        )
        removed  = upcoming[n - 1]
        save_events(user_id, [e for e in events if e["id"] != removed["id"]])
        await update.message.reply_text(f"🗑️ Removed: *{removed['title']}*", parse_mode="Markdown")
    except (ValueError, IndexError):
        await update.message.reply_text("⚠️ Invalid number. Use /events to see the list.")


async def cmd_endweek(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    tasks   = load_tasks(user_id)
    pending = [t for t in tasks if not t.get("done")]
    if not pending:
        await update.message.reply_text("No pending tasks — nothing to review!")
        return
    # Start with every pending task ticked (all done); user unticks what they missed
    context.user_data["review"] = {t["id"] for t in pending}
    await update.message.reply_text(
        "*End of Week Review*\n\n"
        "Every task below is marked ✅ done.\n"
        "Tap any task you *didn't finish* — it'll carry over to next week.\n"
        "Then tap *Confirm*.",
        parse_mode="Markdown",
        reply_markup=review_keyboard(pending, context.user_data["review"]),
    )


async def cmd_schedule(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id  = update.effective_user.id
    register_user(user_id)
    schedule = generate_weekly_schedule(user_id)
    save_schedule(user_id, schedule)
    overflow = schedule.get("_overflow", {})
    await send_schedule(update.message.reply_text, schedule, user_id)
    if overflow.get("tasks"):
        h, m  = divmod(overflow["minutes"], 60)
        dur   = f"{h}h {m}min" if m else f"{h}h"
        names = "\n".join(f"  • {t}" for t in overflow["tasks"])
        await update.message.reply_text(
            f"⚠️ *{dur} of tasks didn't fit this week:*\n{names}\n\n"
            "Add a work day (`/set days`) or reduce task durations to fit them in.",
            parse_mode="Markdown",
        )


async def send_schedule(reply_fn, schedule, user_id):
    """Send schedule, splitting into per-day messages if it exceeds Telegram's 4096 char limit."""
    full = format_schedule(schedule, user_id)
    if len(full) <= 4096:
        await reply_fn(full, parse_mode="Markdown", reply_markup=confirm_keyboard())
        return

    # Send one message per day
    days = [(d, v) for d, v in schedule.items() if not d.startswith("_")]
    for i, (day, data) in enumerate(days):
        date_obj = datetime.strptime(data["date"], "%Y-%m-%d")
        lines = [f"*{date_obj.strftime('%a  %-d %b')}*"]
        for b in data["blocks"]:
            line = _fmt_block(b)
            if line:
                lines.append(line)
        is_last = i == len(days) - 1
        await reply_fn(
            "\n".join(lines),
            parse_mode="Markdown",
            reply_markup=confirm_keyboard() if is_last else None,
        )


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query   = update.callback_query
    await query.answer()
    data    = query.data
    user_id = query.from_user.id

    if data == "confirm":
        await query.edit_message_text(
            "🎯 *Schedule locked in!*\n\nTime to get to work 💼\nYou've got this!",
            parse_mode="Markdown",
        )

    elif data == "edit":
        await query.edit_message_text(
            "No problem — update your tasks then /schedule again to regenerate."
        )

    elif data.startswith("pri:"):
        _, task_id_str, level = data.split(":")
        task_id = int(task_id_str)
        tasks   = load_tasks(user_id)
        for t in tasks:
            if t["id"] == task_id:
                t["priority"] = level
                break
        save_tasks(user_id, tasks)
        await query.edit_message_text(
            f"{PRIORITY_EMOJI[level]} Priority set to *{level.capitalize()}*!\n\nHow long will this take?",
            parse_mode="Markdown",
            reply_markup=duration_keyboard(task_id),
        )

    elif data.startswith("dur:"):
        _, task_id_str, mins_str = data.split(":")
        task_id  = int(task_id_str)
        minutes  = int(mins_str)
        tasks    = load_tasks(user_id)
        title = priority = ""
        for t in tasks:
            if t["id"] == task_id:
                t["duration_minutes"] = minutes
                title    = t["title"]
                priority = t.get("priority", "medium")
                break
        save_tasks(user_id, tasks)
        await query.edit_message_text(
            f"{PRIORITY_EMOJI.get(priority, '🟡')} *{title}*  ·  {fmt_duration(minutes)}\n\nWhat type of work is this?",
            parse_mode="Markdown",
            reply_markup=category_keyboard(task_id),
        )

    elif data.startswith("cat:"):
        _, task_id_str, cat = data.split(":")
        task_id  = int(task_id_str)
        tasks    = load_tasks(user_id)
        title = priority = ""
        duration = 90
        for t in tasks:
            if t["id"] == task_id:
                t["category"] = cat
                title    = t["title"]
                priority = t.get("priority", "medium")
                duration = t.get("duration_minutes", 90)
                break
        save_tasks(user_id, tasks)
        info = CATEGORIES.get(cat, {"emoji": "💼", "label": cat.capitalize()})
        await query.edit_message_text(
            f"✅ *{title}*\n"
            f"{PRIORITY_EMOJI.get(priority, '🟡')} {priority.capitalize()}  ·  "
            f"{fmt_duration(duration)}  ·  {info['emoji']} {info['label']}\n\n"
            "Task saved! Send another or /list to see all.",
            parse_mode="Markdown",
        )

    # ── End-of-week review ───────────────────────────────────────────────────

    elif data.startswith("rv:"):
        task_id  = int(data.split(":")[1])
        done_ids = context.user_data.get("review", set())
        if task_id in done_ids:
            done_ids.discard(task_id)
        else:
            done_ids.add(task_id)
        context.user_data["review"] = done_ids
        pending = [t for t in load_tasks(user_id) if not t.get("done")]
        await query.edit_message_reply_markup(reply_markup=review_keyboard(pending, done_ids))

    elif data == "rv_confirm":
        done_ids = context.user_data.pop("review", set())
        tasks    = load_tasks(user_id)
        marked   = [t for t in tasks if t["id"] in done_ids]
        carried  = [t for t in tasks if not t.get("done") and t["id"] not in done_ids]
        for t in tasks:
            if t["id"] in done_ids:
                t["done"] = True
        save_tasks(user_id, tasks)
        msg = f"Week done! Marked *{len(marked)}* task{'s' if len(marked) != 1 else ''} complete."
        if carried:
            names = "\n".join(f"  • {t['title']}" for t in carried)
            msg  += f"\n\nCarried over to next week:\n{names}"
        await query.edit_message_text(msg, parse_mode="Markdown")

    elif data == "rv_cancel":
        context.user_data.pop("review", None)
        await query.edit_message_text("Review cancelled.")

    # ── Onboarding flow ──────────────────────────────────────────────────────

    elif data.startswith("ob_day:"):
        day_num = int(data.split(":")[1])
        ob   = context.user_data.setdefault("ob", {"work_day_nums": [1, 2, 3]})
        days = set(ob["work_day_nums"])
        days.discard(day_num) if day_num in days else days.add(day_num)
        ob["work_day_nums"] = sorted(days)
        await query.edit_message_text(
            "*Which days do you work?*\n_(tap to toggle on/off, then confirm)_",
            parse_mode="Markdown",
            reply_markup=ob_days_keyboard(days),
        )

    elif data == "ob_day_done":
        ob   = context.user_data.get("ob", {})
        days = ob.get("work_day_nums", [1, 2, 3])
        if not days:
            await query.answer("Select at least one day!", show_alert=True)
            return
        day_str = "  ·  ".join(DAY_NAMES[d] for d in sorted(days))
        ob["step"] = "start_hour"
        await query.edit_message_text(
            f"✅ Work days: *{day_str}*\n\n" + OB_QUESTIONS["start_hour"],
            parse_mode="Markdown",
        )


# ─── ERROR HANDLER ────────────────────────────────────────────────────────────

async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.error("Exception while handling update:", exc_info=context.error)
    if isinstance(update, Update) and update.effective_message:
        await update.effective_message.reply_text(
            "⚠️ Something went wrong. Please try again or use /start to reset."
        )


# ─── SUNDAY AUTO-NOTIFY ───────────────────────────────────────────────────────

async def sunday_notify(context: ContextTypes.DEFAULT_TYPE):
    for user_id in get_all_users():
        try:
            schedule = generate_weekly_schedule(user_id)
            save_schedule(user_id, schedule)
            await context.bot.send_message(
                chat_id=user_id,
                text="🗓️ *Sunday check-in!* Here's your plan for next week:",
                parse_mode="Markdown",
            )
            await send_schedule(
                lambda *a, **kw: context.bot.send_message(chat_id=user_id, *a, **kw),
                schedule, user_id,
            )
        except Exception as e:
            logger.warning(f"Failed to notify user {user_id}: {e}")


# ─── MIGRATE LEGACY DATA ──────────────────────────────────────────────────────

def migrate_legacy(owner_id):
    """Move old single-user files into the data/ folder for the bot owner."""
    for name in ("tasks", "schedule", "config"):
        old = f"{name}.json"
        new = _path(owner_id, name)
        if os.path.exists(old) and not os.path.exists(new):
            os.makedirs(DATA_DIR, exist_ok=True)
            os.rename(old, new)
            logger.info(f"Migrated {old} → {new}")


# ─── MAIN ─────────────────────────────────────────────────────────────────────

def main():
    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start",    cmd_start))
    app.add_handler(CommandHandler("setup",    cmd_setup))
    app.add_handler(CommandHandler("set",      cmd_set))
    app.add_handler(CommandHandler("add",      cmd_add))
    app.add_handler(CommandHandler("list",     cmd_list))
    app.add_handler(CommandHandler("category", cmd_category))
    app.add_handler(CommandHandler("priority", cmd_priority))
    app.add_handler(CommandHandler("duration", cmd_duration))
    app.add_handler(CommandHandler("deadline",  cmd_deadline))
    app.add_handler(CommandHandler("depends",   cmd_depends))
    app.add_handler(CommandHandler("undepends", cmd_undepends))
    app.add_handler(CommandHandler("done",      cmd_done))
    app.add_handler(CommandHandler("delete",    cmd_delete))
    app.add_handler(CommandHandler("clear",     cmd_clear))
    app.add_handler(CommandHandler("schedule",  cmd_schedule))
    app.add_handler(CommandHandler("endweek",   cmd_endweek))
    app.add_handler(CommandHandler("event",     cmd_event))
    app.add_handler(CommandHandler("events",    cmd_events))
    app.add_handler(CommandHandler("delevent",  cmd_delevent))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.add_error_handler(error_handler)

    cfg = load_config(0)  # default config for sunday notify hour
    app.job_queue.run_daily(
        sunday_notify,
        time=dtime(DEFAULT_CONFIG["sunday_notify_hour"], 0),
        days=(6,),
    )

    async def post_init(app):
        await app.bot.set_my_commands([
            ("start",    "Start the bot / show help"),
            ("list",     "View all your tasks"),
            ("schedule", "Preview next week's plan"),
            ("setup",    "View your weekly template"),
            ("set",      "Change a template setting"),
            ("priority", "Change task priority"),
            ("duration", "Change task duration"),
            ("category", "Change task category"),
            ("deadline",  "Set a task deadline"),
            ("depends",   "Schedule task after another"),
            ("undepends", "Remove a dependency"),
            ("done",      "Mark a task as complete"),
            ("delete",    "Remove a task"),
            ("clear",     "Remove all completed tasks"),
            ("endweek",   "End-of-week review — tick off completed tasks"),
            ("event",     "Add a fixed event (appointment, meeting, etc.)"),
            ("events",    "List upcoming fixed events"),
            ("delevent",  "Remove a fixed event"),
        ])

    app.post_init = post_init

    logger.info("Bot is running…")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
