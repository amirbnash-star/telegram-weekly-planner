#!/usr/bin/env python3
"""
Telegram Weekly Planner Bot — Multi-user
- Every user who sends /start gets their own private task list, schedule, and config
- Share the bot username with anyone — their data is fully separate
- Every Sunday at 8 PM each registered user gets their own suggested schedule
"""

import asyncio
import contextvars
import html
import json
import os
import re
import tempfile
import logging
import math
from collections import defaultdict
from datetime import date, datetime, timedelta, time as dtime
from zoneinfo import ZoneInfo
import coach
import mydata
import faq
import journal
import life
import nudges
import timezones
import understand
import voice
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup
from telegram.error import BadRequest, NetworkError, TimedOut
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    CallbackQueryHandler, TypeHandler, filters, ContextTypes,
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
    "personal": {"emoji": "🏠", "label": "Personal",    "weight": 1},
    "side":     {"emoji": "🛠", "label": "Side project", "weight": 2},
}

DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
DAY_MAP   = {
    "mon": 0, "monday": 0, "tue": 1, "tuesday": 1,
    "wed": 2, "wednesday": 2, "thu": 3, "thursday": 3,
    "fri": 4, "friday": 4, "sat": 5, "saturday": 5,
    "sun": 6, "sunday": 6,
}
# Abuse limits: anyone with the bot link can message it.
MAX_VOICE_SECONDS = int(os.environ.get("MAX_VOICE_SECONDS", "180"))
MAX_VOICE_BYTES   = 2 * 1024 * 1024     # 3 min of Telegram voice is ~0.7 MB
VOICE_PER_HOUR    = 20                  # voice notes per user per hour
# Claude costs money: only these Telegram user IDs get it, up to a daily number of calls.
AI_USERS       = {int(x) for x in os.environ.get("AI_USERS", "").replace(" ", "").split(",") if x}
AI_DAILY_LIMIT = int(os.environ.get("AI_DAILY_LIMIT", "25"))
AI_PARSE_DAILY_LIMIT = int(os.environ.get("AI_PARSE_DAILY_LIMIT", "80"))   # voice notes understood by Claude
AI_JOURNAL_DAILY_LIMIT = int(os.environ.get("AI_JOURNAL_DAILY_LIMIT", "20"))   # journal replies from Claude
MAX_QUESTION_CHARS = 500
# ──────────────────────────────────────────────────────────────────────────────

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)
# httpx logs every request URL at INFO, and Telegram URLs contain the bot token
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpx2").setLevel(logging.WARNING)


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

def unregister_user(user_id):
    users = get_all_users()
    if user_id in users:
        _atomic_write(_users_path(), [u for u in users if u != user_id])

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
        today      = now_local().date()
        target_dow = DAY_MAP[s]
        delta      = (target_dow - today.weekday()) % 7
        return today + timedelta(days=delta)
    return datetime.strptime(s, "%Y-%m-%d").date()


def urgency_score(task):
    """0 = overdue, 1 = ≤3 days, 2 = ≤7 days, 3 = ≤14 days, 4 = future, 10 = no deadline."""
    dl = task.get("deadline")
    if not dl:
        return 10
    today = now_local().date()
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


# ─── KEYBOARDS ────────────────────────────────────────────────────────────────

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
        [
            InlineKeyboardButton("🏠 Personal",     callback_data=f"cat:{task_id}:personal"),
            InlineKeyboardButton("🛠 Side project", callback_data=f"cat:{task_id}:side"),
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
    "start_hour":  "⏰ What hour does work start?\n_Type a number 0–23, e.g. `9` for 9:00 AM_",
    "end_hour":    "🏁 What hour does work end?\n_Type a number 0–23, e.g. `17` for 5:00 PM_",
    "block_mins":  "📦 How long should each work block be?\n_Type in minutes, e.g. `150` for 2.5 h_",
    "break_mins":  "☕ How long should breaks be between blocks?\n_Type in minutes, e.g. `30`_",
    "sleep_hours": "😴 How many hours of sleep do you need?\n_Type a number, e.g. `4`_",
    "tz":          "🌍 Last one: what time is it where you are?\n_Tap your time, or type your city_",
}

def tz_keyboard():
    """Cities with their time now, so you can match it to your own clock."""
    btns = [InlineKeyboardButton(f"{label} {datetime.now(ZoneInfo(zone)):%H:%M}", callback_data=f"tz:{zone}")
            for label, zone in timezones.COMMON]
    return InlineKeyboardMarkup([btns[i:i + 2] for i in range(0, len(btns), 2)])


# ─── HANDLERS ─────────────────────────────────────────────────────────────────

HELP_TEXT = (
    "👋 <b>Your ADHD-friendly week planner</b>\n\n"
    "🎙️ <b>Just talk.</b> Hold the mic and say what you need to do — "
    "\"call the bank tomorrow at 10, it's urgent, and book a haircut Saturday\". "
    "I add the tasks, ask what's missing (answer by voice or a tap), and plan your week. "
    "Say \"done 2\", \"move 3 to Friday\", \"show my list\" or \"what now\" too. "
    "Typing works the same.\n\n"
    "<b>Every day</b>\n"
    "/today — today's plan, tap to tick things off\n"
    "/now — what to do right now, and what's next\n"
    "The buttons under the message box do the same: What now · Today · Add · I'm stuck\n"
    "/nudges — a reminder just before each block: Start, Snooze or Skip\n"
    "/journal — say how it's going; I help you reset and spot patterns\n"
    "/briefs on — morning, afternoon and evening check-ins with coaching from Claude\n\n"
    "<b>Every week</b>\n"
    "/plan — plan the week: work hours, partner, family, exercise, side project, down time\n"
    "/review — rate what worked; Claude suggests changes you can apply with one tap\n"
    "/coach <i>question</i> — ask about habits, routines, your schedule\n\n"
    "<b>Settings</b>\n"
    "/areas — life areas and weekly hours · /fixed — work hours and routines\n"
    "/setup — everything at a glance · /set — day start/end and buffer\n\n"
    "<b>Tasks</b>\n"
    "/list · /done <i>n</i> · /delete <i>n</i> · /priority <i>n level</i> · /duration <i>n min</i>\n"
    "/category <i>n type</i> · /deadline <i>n YYYY-MM-DD</i> · /depends <i>n other</i> · /clear\n"
    "/event <i>day HH:MM HH:MM title</i> · /events · /delevent <i>n</i> · /endweek\n\n"
    "Work tasks (deep, review, planning, calls, admin) go on a daily work list you pick from during "
    "work hours. 🏠 Personal tasks get their own slot; 🛠 side-project tasks ride on side-project time.\n\n"
    "❓ <b>/faq</b> — step-by-step help for adding, changing and removing anything."
)

# Sent when setup ends: one thing to do now, not the whole command list (that's /start).
FIRST_STEP_TEXT = (
    "🎙️ <b>Now let's fill your week.</b>\n\n"
    "Hold the mic and say 2 or 3 things on your mind, or type them. For example: "
    "\"call the bank tomorrow at 10, it's urgent, and book a haircut Saturday\".\n\n"
    "I'll ask only what's missing, then plan your week around work and the rest of your life.\n\n"
    "Can't start something? Tap 🆘 I'm stuck. /start shows everything I can do."
)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    if is_new_user(user_id):
        context.user_data["ob"] = {"work_day_nums": [0, 1, 2, 3, 4]}
        await update.message.reply_text(
            "👋 Hi! I help you plan your week and actually start things. Talk or type, whichever is easier.\n\n"
            "First, 4 quick questions so the plan fits your life.\n\n"
            "*Which days do you work?*\n_(tap to toggle on/off, then confirm)_",
            parse_mode="Markdown",
            reply_markup=ob_days_keyboard(set([0, 1, 2, 3, 4])),
        )
    else:
        context.user_data.pop("ob", None)
        await update.message.reply_text(HELP_TEXT, parse_mode="HTML", reply_markup=main_keyboard())
        mark_keyboard_given(user_id)


async def cmd_setup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    lf = load_life(user_id)
    b = lf["briefs"]
    text = (
        "⚙️ <b>Your settings</b>\n\n"
        f"🌍 Time zone: {user_tz(user_id)} (now {now_local():%H:%M})\n"
        f"🕖 Day: {lf['day_start']}–{lf['day_end']} · {lf['buffer']} min buffer between blocks\n"
        f"🔔 Briefs: {'on' if lf.get('briefs_on') else 'off'} "
        f"({b['morning']} / {b['afternoon']} / {b['evening']}) · "
        f"review {life.DAY_ABBR[lf['review']['day']]} {lf['review']['time']}\n"
        f"⏰ Nudges: {nudge_state(lf)} · /nudges\n\n"
        + fmt_fixed(lf).split("\n\nAdd:")[0] + "\n\n"
        + fmt_areas(lf).split("\n\nChange:")[0] + "\n\n"
        "Change: /fixed · /areas · /briefs · /timezone · <code>/set day_start 07:00</code> · "
        "<code>/set day_end 23:00</code> · <code>/set buffer 10</code>"
    )
    await update.message.reply_text(text, parse_mode="HTML")


async def cmd_set(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    args = context.args
    lf = load_life(user_id)
    try:
        key, value = args[0].lower(), args[1]
        if key in ("day_start", "day_end"):
            datetime.strptime(value, "%H:%M")
            lf[key] = value
        elif key == "buffer":
            v = int(value)
            if not 0 <= v <= 60:
                raise ValueError
            lf["buffer"] = v
        else:
            raise ValueError
    except (ValueError, IndexError):
        await update.message.reply_text(
            "Usage: <code>/set day_start 07:00</code> · <code>/set day_end 23:00</code> · "
            "<code>/set buffer 10</code> (minutes between blocks)\n"
            "Work hours and routines: /fixed · Life areas: /areas",
            parse_mode="HTML",
        )
        return
    save_life(user_id, lf)
    await update.message.reply_text(f"✅ {key} → {value}\n/plan to rebuild your week with it.")


async def set_timezone(reply_fn, user_id, context, text):
    """Save the zone for a city or zone name, move the briefs to it and confirm. Finishes setup if that's where we are."""
    zone = timezones.find(text)
    if not zone:
        await reply_fn("🤔 I don't know that place. Try the nearest big city, or tap one:", reply_markup=tz_keyboard())
        return
    cfg = load_config(user_id)
    cfg["tz"] = zone
    save_config(user_id, cfg)
    use_tz(user_id)
    context.user_data.pop("journal_until", None)     # a deadline on the old clock
    schedule_user_jobs(context.application.job_queue, user_id)
    in_setup = context.user_data.get("ob", {}).get("step") == "tz"
    await reply_fn(f"✅ {timezones.place(zone)}: it's {now_local():%A %H:%M} for you."
                   + ("" if in_setup else "\n/plan to rebuild your week. /timezone to change it."))
    if in_setup:
        context.user_data.pop("ob")
        await context.bot.send_message(chat_id=user_id, text=FIRST_STEP_TEXT, parse_mode="HTML")


async def cmd_timezone(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    if context.args:
        await set_timezone(update.message.reply_text, user_id, context, " ".join(context.args))
        return
    await update.message.reply_text(
        f"🌍 You're on <b>{timezones.place(str(user_tz(user_id)))}</b> time: {now_local():%A %H:%M}.\n"
        "Wrong? Tap your time, or send your city: <code>/timezone Lisbon</code>",
        parse_mode="HTML", reply_markup=tz_keyboard(),
    )


async def cmd_add(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: /add Review client proposal")
        return
    await _add_task(update, context, " ".join(context.args))


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ob = context.user_data.get("ob", {})
    if journal.is_crisis(update.message.text):      # whatever else we were waiting for
        context.user_data.pop("adding_until", None)
        await journal_entry(update.message, update.effective_user.id, update.message.text)
    elif update.message.text in KB_ACTIONS:         # a keyboard press is never a task or an answer
        await keyboard_press(update, context, update.message.text)
    elif ob.get("step") in OB_QUESTIONS:
        await handle_onboarding_input(update, context)
    elif is_reflection(context.user_data, update.message.text):
        await finish_review(update.message, update.effective_user.id, context.user_data,
                            update.message.text.strip())
    else:
        await process_input(update, context, update.message.text)


async def handle_onboarding_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    ob      = context.user_data["ob"]
    step    = ob["step"]
    text    = update.message.text.strip()

    if step == "tz":
        await set_timezone(update.message.reply_text, user_id, context, text)
        return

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
        ob["step"] = "tz"       # everything else is saved now, so leaving here is fine
        cfg = {**DEFAULT_CONFIG, "work_day_nums": ob.get("work_day_nums", [0, 1, 2, 3, 4])}
        save_config(user_id, cfg)
        lf = load_life(user_id)
        start_hm, end_hm = f"{ob['work_start_hour']:02d}:00", f"{val:02d}:00"
        if end_hm <= start_hm:
            end_hm = "23:59"
        lf["fixed"] = [f for f in lf["fixed"] if f["area"] != "work"] + [{
            "name": "Work", "area": "work", "days": sorted(cfg["work_day_nums"]),
            "start": start_hm, "end": end_hm,
        }]
        save_life(user_id, lf)
        await update.message.reply_text(
            f"🎉 <b>You're set!</b> Work: {life.fmt_days(cfg['work_day_nums'])} {start_hm}–{end_hm}\n\n"
            "I've added starter targets for partner time, family, exercise, a side project and "
            "down time — tweak them with /areas.",
            parse_mode="HTML", reply_markup=main_keyboard(),
        )
        mark_keyboard_given(user_id)
        await update.message.reply_text(OB_QUESTIONS["tz"], parse_mode="Markdown", reply_markup=tz_keyboard())
        return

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


async def _add_task(update: Update, context, title: str):
    """/add: the text is the title as typed; details are asked as follow-ups."""
    await run_actions(update, context, [{"type": "add_task", "title": title[:200]}], title)


def voice_keyboard(n):
    rows = [[InlineKeyboardButton(
        f"✅ Add {n} tasks" if n > 1 else "✅ Add task", callback_data="vc:all")]]
    if n > 1:
        rows.append([InlineKeyboardButton("📝 Keep as one task", callback_data="vc:one")])
    rows.append([InlineKeyboardButton("❌ Cancel", callback_data="vc:no")])
    return InlineKeyboardMarkup(rows)


_transcribe_lock = asyncio.Semaphore(1)   # one transcription at a time on this machine
_voice_times     = defaultdict(list)      # user_id → recent voice-note timestamps


async def handle_voice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg    = update.message
    media  = msg.voice or msg.audio
    # duration and size are claimed by the sender's app: checked here, and enforced again below
    if (media.duration or 0) > MAX_VOICE_SECONDS or not media.file_size or media.file_size > MAX_VOICE_BYTES:
        await msg.reply_text(f"⚠️ Voice notes can be up to {MAX_VOICE_SECONDS // 60} minutes. "
                             "Try a shorter one, or split it in two.")
        return
    now_ts = datetime.now().timestamp()
    recent = [t for t in _voice_times[update.effective_user.id] if now_ts - t < 3600]
    if len(recent) >= VOICE_PER_HOUR:
        await msg.reply_text("⚠️ That's a lot of voice notes this hour — try again in a bit, or type it.")
        return
    _voice_times[update.effective_user.id] = recent + [now_ts]
    status = await msg.reply_text("🎙️ Transcribing…")
    fd, path = tempfile.mkstemp(suffix=".oga")
    os.close(fd)
    try:
        tg_file = await media.get_file()
        await tg_file.download_to_drive(path)
        if os.path.getsize(path) > MAX_VOICE_BYTES:        # real size, not the claimed one
            await status.edit_text("⚠️ That voice note is too big. Try a shorter one.")
            return
        async with _transcribe_lock:
            text = await asyncio.to_thread(voice.transcribe, path, MAX_VOICE_SECONDS)
    except Exception:
        logger.exception("Voice transcription failed")
        await status.edit_text("⚠️ Couldn't transcribe that voice note. Please try again or type it.")
        return
    finally:
        os.remove(path)

    if is_reflection(context.user_data, text) and not journal.is_crisis(text):
        await status.edit_text(f"🎙️ “{text}”")
        await finish_review(msg, update.effective_user.id, context.user_data, text)
        return

    if not text:
        await status.edit_text("🤷 I couldn't hear anything in that. Try again?")
        return
    await status.edit_text(f"🎙️ “{text}”")
    await process_input(update, context, text)


async def _prompt_next_voice_task(message, context):
    """Ask priority for the next task created from a voice note, if any remain."""
    queue = context.user_data.get("voice_queue", [])
    if not queue:
        context.user_data.pop("voice_current", None)
        return
    task_id, title = queue.pop(0)
    context.user_data["voice_current"] = task_id
    left = f"  _({len(queue)} more after this)_" if queue else ""
    await message.reply_text(
        f"✅ *{title}* added!{left}\n\nWhat's the priority?",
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
    today      = now_local().date()
    pending_ids = {t["id"] for t in tasks if not t.get("done")}
    id_to_title = {t["id"]: t["title"] for t in tasks}
    lines = ["📋 *To do:*\n"]
    order = [(i, t) for i, t in enumerate(tasks, 1) if not t.get("done")]
    done  = [(i, t) for i, t in enumerate(tasks, 1) if t.get("done")]
    if not order:
        lines.append("_Nothing left — nice!_")
    for n, (i, t) in enumerate(order + done):
        if done and n == len(order):
            lines.append("\n✅ *Completed:*\n")
        status  = "✅" if t["done"] else "⬜"
        pri     = PRIORITY_EMOJI.get(t.get("priority", "medium"), "🟡")
        cat     = CATEGORIES.get(t.get("category", "deep"), {}).get("emoji", "💼")
        dur_str = fmt_duration(t.get("duration_minutes", 90))
        line    = f"{status} {i}. {pri} {cat} {t['title']}  _{dur_str}_"
        if not t.get("done") and (t.get("day") or t.get("part")):
            line += f"  🗓 {fmt_when({**t, 'deadline': None})}"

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

    if order:
        lines.append("\n_Finished something? Say 🎙️ “done 2 and 5” or send_ `/done 2 5`")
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
    try:
        numbers = [int(a.strip(",")) for a in context.args]
    except ValueError:
        numbers = []
    tasks = load_tasks(user_id)
    if not numbers or any(not 1 <= n <= len(tasks) for n in numbers):
        await update.message.reply_text("Usage: /done 2  or  /done 2 5 7  (numbers from /list)\n"
                                        "Or just say it: 🎙️ “done 2 and 5”.")
        return
    complete_tasks(user_id, [tasks[n - 1]["id"] for n in numbers])
    names = "\n".join(f"  ✅ {n}. {tasks[n - 1]['title']}" for n in numbers)
    await update.message.reply_text(f"🎉 Done and off your schedule:\n{names}")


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
    today    = now_local().date()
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
    today = now_local().date()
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
    await cmd_plan(update, context)


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query   = update.callback_query
    await query.answer()
    data    = query.data
    user_id = query.from_user.id
    context.user_data.pop("adding_until", None)     # they moved on from ➕ Add

    if data == "confirm":
        await query.edit_message_text(
            "🎯 *Schedule locked in!*\n\nTime to get to work 💼\nYou've got this!",
            parse_mode="Markdown",
        )

    elif data == "edit":
        await query.edit_message_text(
            "No problem — update your tasks then /schedule again to regenerate."
        )

    elif data == "noop":
        pass

    elif data.startswith("tz:"):
        await set_timezone(query.edit_message_text, user_id, context, data[3:])

    elif data.startswith("jr:"):
        await journal_callback(query, user_id, data)

    elif data.startswith("ng:"):
        await nudge_callback(query, user_id, data)

    elif data.startswith("st:"):
        await stuck_callback(query, user_id, data)

    elif data.startswith("vd:"):
        await resolve_confirm(query.edit_message_text, user_id, context, data.split(":")[1])

    elif data.startswith("as:"):
        _, tid, field, value = data.split(":", 3)
        ask = context.user_data.get("ask")
        if not ask or str(ask.get("cur")) != tid:
            await query.edit_message_reply_markup(reply_markup=None)   # an old question
            return
        if field in ("skip", "skipall"):
            answer, shown = (field, None), ("skipped" if field == "skip" else "planning the rest with defaults")
        else:
            fields = {"priority": lambda v: {"priority": v},
                      "minutes": lambda v: {"minutes": int(v)},
                      "category": lambda v: {"category": v},
                      "when": lambda v: {"when": {"any": True} if v == "any" else {"day": v}}}[field](value)
            answer = ("fields", fields)
            shown = (CATEGORIES[value]["label"] if field == "category" else
                     fmt_duration(int(value)) if field == "minutes" else
                     ("any time" if value == "any" else fmt_date(value)) if field == "when" else value)
        ask["msg"] = None
        await query.edit_message_text(query.message.text_html + f"\n✓ <b>{esc(shown)}</b>", parse_mode="HTML")
        await answer_followup(user_id, context, "", field_answer=answer)

    elif data == "undo":
        undo = context.user_data.pop("undo", None)
        if not undo:
            await query.edit_message_reply_markup(reply_markup=None)
            return
        if undo["tasks"]:
            delete_tasks(user_id, undo["tasks"])
        if undo["events"]:
            save_events(user_id, [e for e in load_events(user_id) if e["id"] not in set(undo["events"])])
            make_plan(user_id)
        ask = context.user_data.get("ask")
        if ask:
            gone = set(undo["tasks"])
            ask["queue"] = [t for t in ask["queue"] if t not in gone]
            ask["new"] = [t for t in ask["new"] if t not in gone]
            if ask.get("cur") in gone:
                await _clear_ask_buttons(context, user_id, ask)
                ask["cur"], ask["field"] = None, None
                if ask["queue"]:
                    await ask_next(user_id, context)
                else:
                    context.user_data.pop("ask", None)
        await query.edit_message_text("↩️ Undone — " + query.message.text, parse_mode=None)

    elif data == "faq_menu":
        await query.edit_message_text(faq.INTRO, parse_mode="HTML", reply_markup=faq_menu())

    elif data.startswith("faq:"):
        text = faq.page(data.split(":", 1)[1])
        if text:
            await query.edit_message_text(text, parse_mode="HTML", reply_markup=faq_back())

    elif data.startswith("mk:"):
        _, iso, item_id = data.split(":", 2)
        store = load_days(user_id)
        day = store.get(iso)
        if not day:
            await query.answer("That day isn't in your plan any more.", show_alert=True)
            return
        for i in day["items"]:
            if i["id"] == item_id:
                i["status"] = STATUS_NEXT[i.get("status")]
                break
        save_days(user_id, store)
        await query.edit_message_reply_markup(reply_markup=day_keyboard(day, user_id))

    elif data.startswith("wl:"):
        _, iso, task_id = data.split(":", 2)
        tasks = load_tasks(user_id)
        t = next((t for t in tasks if t["id"] == int(task_id)), None)
        if t and not t.get("done"):
            complete_tasks(user_id, [t["id"]])
        elif t:
            t["done"] = False
            save_tasks(user_id, tasks)
        day = load_days(user_id).get(iso)
        if day:
            await query.edit_message_reply_markup(reply_markup=day_keyboard(day, user_id))

    elif data.startswith("rw:"):
        rv = context.user_data.get("review2")
        if not rv:
            await query.answer("That review has expired — send /review.", show_alert=True)
            return
        _, n, rating = data.split(":")
        key = rv["items"][int(n)]["key"]
        if rv["ratings"].get(key) == rating:
            rv["ratings"].pop(key)
        else:
            rv["ratings"][key] = rating
        await query.edit_message_reply_markup(reply_markup=review_keyboard_v2(rv["items"], rv["ratings"]))

    elif data == "rw_done":
        if not context.user_data.get("review2"):
            await query.answer("That review has expired — send /review.", show_alert=True)
            return
        context.user_data["awaiting"] = "reflection"
        await query.edit_message_text(
            "📝 Anything to add? What worked, what didn't, what got in the way?\n\n"
            "Send a text or a voice note — or tap Skip.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("Skip →", callback_data="rw_skip")]]),
        )

    elif data == "rw_skip":
        await query.edit_message_reply_markup(reply_markup=None)
        await finish_review(query.message, user_id, context.user_data, "")

    elif data.startswith("ap:"):
        await apply_suggestion(query, user_id, int(data.split(":")[1]))

    elif data == "plan_next":
        plan = make_plan(user_id, life.next_monday(now_local().date()))
        await reply_long(query.message.reply_text, format_plan(user_id, plan))

    elif data.startswith("vc:"):
        pending = context.user_data.pop("voice", None)
        if not pending:
            await query.edit_message_text("That voice note has expired — send it again.")
            return
        choice = data.split(":")[1]
        if choice == "no":
            await query.edit_message_text("❌ Voice note discarded.")
            return
        titles = pending["tasks"] if choice == "all" else [pending["transcript"]]
        await query.edit_message_text(
            f"📥 Added {len(titles)} task{'s' if len(titles) != 1 else ''}:\n" + "\n".join(f"  • {t}" for t in titles))
        await start_tasks(user_id, context, [{"type": "add_task", "title": t} for t in titles])
        await ask_next(user_id, context)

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
        if context.user_data.get("voice_current") == task_id:
            await _prompt_next_voice_task(query.message, context)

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


# ─── VOICE-FIRST ASSISTANT ────────────────────────────────────────────────────
# Every voice note and typed message goes through process_input(): it answers a
# pending question, runs a command, or turns what was said into tasks, then asks
# follow-ups (priority → length → type → when) that can be answered by voice,
# typing or a button. When the questions are done the week is re-planned.

FIELD_LABEL = {"priority": "priority", "minutes": "length", "category": "type of task", "when": "day or time"}
ASK_TEXT = {
    "priority": "How important is it?\n🎙️ Say “high”, “medium” or “low”, or tap.",
    "minutes":  "How long will it take?\n🎙️ e.g. “20 minutes”, “an hour”, “two hours”.",
    "category": "What kind of task is it?\n🎙️ e.g. “work”, “personal”, “side project”, “a call”, “emails”.",
    "when":     "When do you want to do it?\n🎙️ e.g. “tomorrow evening”, “Friday at 3”, “by Thursday”, “any time”.",
}


def fmt_date(iso):
    return date.fromisoformat(iso).strftime("%a %-d %b")


def fmt_when(t):
    """'Tue 15 Dec 10:00', 'Fri evening', 'by Thu 17 Dec', or ''."""
    bits = []
    if t.get("day"):
        bits.append(fmt_date(t["day"]))
    if t.get("time"):
        bits.append(t["time"])
    elif t.get("part"):
        bits.append(t["part"])
    if t.get("deadline"):
        bits.append(f"by {fmt_date(t['deadline'])}")
    return " ".join(bits)


def describe_task(t, known):
    bits = []
    if "priority" in known:
        bits.append(f"{PRIORITY_EMOJI.get(t['priority'], '🟡')} {t['priority']}")
    if "minutes" in known:
        bits.append(fmt_duration(t["duration_minutes"]))
    if "category" in known:
        c = CATEGORIES.get(t["category"], {})
        bits.append(f"{c.get('emoji', '')} {c.get('label', t['category'])}")
    if "when" in known and (w := fmt_when(t)):
        bits.append(f"📅 {w}")
    return f"<b>{esc(t['title'])}</b>" + (f" · {' · '.join(bits)}" if bits else "")


def apply_fields(task, fields, today=None):
    """Write spoken details onto a task. Returns the set of fields that are now known."""
    today = today or now_local().date()
    known = set()
    if fields.get("priority") in PRIORITY_ORDER:
        task["priority"] = fields["priority"]
        known.add("priority")
    if isinstance(fields.get("minutes"), int) and 5 <= fields["minutes"] <= 12 * 60:
        task["duration_minutes"] = fields["minutes"]
        known.add("minutes")
    if fields.get("category") in CATEGORIES:
        task["category"] = fields["category"]
        known.add("category")
    w = fields.get("when") or {}
    if w:
        if w.get("any"):
            task["day"] = task["time"] = task["part"] = None
        if w.get("deadline"):
            task["deadline"] = w["deadline"]
        if w.get("day"):
            task["day"] = w["day"]
            task["part"] = task["time"] = None
        if w.get("time"):
            task["time"] = w["time"]
            if not task.get("day"):   # "at 3" with no day: the next 3 o'clock
                later = w["time"] > now_local().strftime("%H:%M")
                task["day"] = (today if later else today + timedelta(days=1)).isoformat()
        if w.get("part"):
            task["part"] = w["part"]
            task["time"] = None if not w.get("time") else task["time"]
        known.add("when")
    return known


def _create_task(user_id, title, fields=None):
    """New task with defaults; returns (task_id, fields the user actually gave)."""
    register_user(user_id)
    tasks   = load_tasks(user_id)
    task_id = max((t["id"] for t in tasks), default=0) + 1
    task = {
        "id": task_id, "title": title, "done": False,
        "priority": "medium", "duration_minutes": 60,
        "category": "personal", "created": now_local().isoformat(),
        "deadline": None, "depends_on": [], "day": None, "time": None, "part": None,
    }
    known = apply_fields(task, fields or {})
    tasks.append(task)
    save_tasks(user_id, tasks)
    return task_id, known


def _unschedule(user_id, task_ids):
    """Take tasks out of today's remaining plan and all future days."""
    now = now_local()
    today, hm = now.date().isoformat(), now.strftime("%H:%M")
    store = load_days(user_id)
    changed = False
    for iso, day in store.items():
        if iso < today:
            continue
        keep = [i for i in day["items"]
                if not (i.get("task_id") in task_ids and (iso > today or i["start"] > hm))]
        if iso > today:   # today's work list keeps them, shown as ✅
            wl = [w for w in day.get("work_list", []) if w["task_id"] not in task_ids]
            if len(wl) != len(day.get("work_list", [])):
                day["work_list"], changed = wl, True
        if len(keep) != len(day["items"]):
            day["items"], changed = keep, True
    if changed:
        save_days(user_id, store)


def _forget_today(user_id, task_id):
    """A new time was chosen for a task: its block today, even a skipped one, no longer counts."""
    store = load_days(user_id)
    day = store.get(now_local().date().isoformat())
    if day and any(i.get("task_id") == task_id for i in day["items"]):
        day["items"] = [i for i in day["items"] if i.get("task_id") != task_id]
        save_days(user_id, store)


def complete_tasks(user_id, task_ids):
    """Mark tasks done and take them out of today's remaining and future plan."""
    task_ids = set(task_ids)
    tasks = load_tasks(user_id)
    for t in tasks:
        if t["id"] in task_ids:
            t["done"] = True
    save_tasks(user_id, tasks)
    _unschedule(user_id, task_ids)


def delete_tasks(user_id, task_ids):
    task_ids = set(task_ids)
    tasks = [t for t in load_tasks(user_id) if t["id"] not in task_ids]
    for t in tasks:
        t["depends_on"] = [d for d in t.get("depends_on", []) if d not in task_ids]
    save_tasks(user_id, tasks)
    _unschedule(user_id, task_ids)


# ── yes/no confirmations (done, delete) ──────────────────────────────────────

def confirm_keyboard(kind):
    yes = {"done": "✅ Yes, mark done", "delete": "🗑 Yes, delete"}[kind]
    rows = [[InlineKeyboardButton(yes, callback_data="vd:yes")]]
    if kind == "done":
        rows.append([InlineKeyboardButton("➕ No — add it as a task", callback_data="vd:add"),
                      InlineKeyboardButton("❌ Cancel", callback_data="vd:no")])
    else:
        rows.append([InlineKeyboardButton("❌ Cancel", callback_data="vd:no")])
    return InlineKeyboardMarkup(rows)


async def offer_confirm(reply_fn, user_id, context, kind, numbers, text):
    """Ask to confirm completing or deleting tasks by their /list numbers."""
    tasks = load_tasks(user_id)
    found   = [n for n in numbers if 1 <= n <= len(tasks)]
    missing = [n for n in numbers if n not in found]
    if not found:
        await reply_fn(f"There's no task number {', '.join(map(str, missing))} — /list shows the numbers.")
        return True
    lines = []
    for n in found:
        t = tasks[n - 1]
        lines.append(f"{n}. {t['title']}" + ("  (already done)" if kind == "done" and t.get("done") else ""))
    note = f"\n\nNo task number {', '.join(map(str, missing))} — check /list." if missing else ""
    context.user_data["confirm"] = {"kind": kind, "ids": [tasks[n - 1]["id"] for n in found], "text": text}
    them = "these" if len(found) > 1 else "this"
    q = f"Mark {them} as done?" if kind == "done" else f"Delete {them}?"
    await reply_fn(f"{q}\n\n" + "\n".join(lines) + note + "\n\n🎙️ Say “yes” or “no”, or tap.",
                   reply_markup=confirm_keyboard(kind))
    return True


async def offer_done(reply_fn, user_id, context, numbers, text):
    return await offer_confirm(reply_fn, user_id, context, "done", numbers, text)


async def resolve_confirm(reply_fn, user_id, context, choice):
    """choice: 'yes', 'no' or 'add'. reply_fn edits the question or sends a new message."""
    pending = context.user_data.pop("confirm", None)
    if not pending:
        await reply_fn("That has expired — say it again.")
        return
    if choice == "yes" and pending["kind"] == "done":
        complete_tasks(user_id, pending["ids"])
        titles = [t["title"] for t in load_tasks(user_id) if t["id"] in set(pending["ids"])]
        await reply_fn("🎉 Done and off your schedule:\n" + "\n".join(f"  ✅ {t}" for t in titles)
                       + "\n\n/list to see what's left.")
    elif choice == "yes":
        titles = [t["title"] for t in load_tasks(user_id) if t["id"] in set(pending["ids"])]
        delete_tasks(user_id, pending["ids"])
        await reply_fn("🗑 Deleted:\n" + "\n".join(f"  • {t}" for t in titles)
                       + "\n\nThe numbers in /list have moved up.")
    elif choice == "add":
        await reply_fn(f"OK — adding “{pending['text']}” as a task.")
        await start_tasks(user_id, context, [{"type": "add_task", "title": pending["text"]}])
        await ask_next(user_id, context)
    else:
        await reply_fn("Cancelled — nothing changed.")


# ── follow-up questions ──────────────────────────────────────────────────────

def ask_keyboard(task_id, field, task):
    p = f"as:{task_id}:{field}:"
    if field == "priority":
        rows = [[InlineKeyboardButton("🔴 High", callback_data=p + "high"),
                 InlineKeyboardButton("🟡 Medium", callback_data=p + "medium"),
                 InlineKeyboardButton("🟢 Low", callback_data=p + "low")]]
    elif field == "minutes":
        rows = [[InlineKeyboardButton(lbl, callback_data=p + str(m))
                 for lbl, m in (("15 min", 15), ("30 min", 30), ("1 h", 60), ("2 h", 120), ("3 h", 180))]]
    elif field == "category":
        rows = [[InlineKeyboardButton("💼 Work", callback_data=p + "deep"),
                 InlineKeyboardButton("🏠 Personal", callback_data=p + "personal"),
                 InlineKeyboardButton("🛠 Side project", callback_data=p + "side")],
                [InlineKeyboardButton("📞 Call", callback_data=p + "calls"),
                 InlineKeyboardButton("📧 Email/admin", callback_data=p + "admin"),
                 InlineKeyboardButton("📋 Review", callback_data=p + "review"),
                 InlineKeyboardButton("🗂️ Planning", callback_data=p + "planning")]]
    else:
        today = now_local().date()
        days = [today + timedelta(days=i) for i in range(7)]
        rows = [[InlineKeyboardButton("Today", callback_data=p + days[0].isoformat()),
                 InlineKeyboardButton("Tomorrow", callback_data=p + days[1].isoformat())],
                [InlineKeyboardButton(d.strftime("%a"), callback_data=p + d.isoformat()) for d in days[2:]],
                [InlineKeyboardButton("🤷 Any time — you pick", callback_data=p + "any")]]
    rows.append([InlineKeyboardButton("⏭ Skip", callback_data=f"as:{task_id}:skip:"),
                 InlineKeyboardButton("⏩ Just plan it", callback_data=f"as:{task_id}:skipall:")])
    return InlineKeyboardMarkup(rows)


def _task_by_id(tasks, task_id):
    return next((t for t in tasks if t["id"] == task_id), None)


async def _clear_ask_buttons(context, user_id, ask):
    if ask.get("msg"):
        try:
            await context.bot.edit_message_reply_markup(chat_id=user_id, message_id=ask["msg"], reply_markup=None)
        except Exception:
            pass
        ask["msg"] = None


async def ask_next(user_id, context, note=None):
    """Ask the next missing detail, or finish (re-plan and say where things went).

    note: a line shown first, e.g. what was just understood."""
    ask = context.user_data.get("ask")
    if not ask:
        return
    await _clear_ask_buttons(context, user_id, ask)
    tasks = load_tasks(user_id)
    while True:
        if ask.get("cur") is None:
            if not ask["queue"]:
                await finish_followups(user_id, context, note)
                return
            ask["cur"] = ask["queue"].pop(0)
        task = _task_by_id(tasks, ask["cur"])
        known = set(ask["known"].get(str(ask["cur"]), []))
        missing = [f for f in understand.FIELDS if f not in known]
        if task and not task.get("done") and missing:
            break
        ask["cur"], ask["field"] = None, None
    ask["field"] = missing[0]
    total = len(ask["new"])
    pos = ask["new"].index(task["id"]) + 1 if task["id"] in ask["new"] else 1
    head = f"<b>{esc(task['title'])}</b>" + (f"  <i>(task {pos} of {total})</i>" if total > 1 else "")
    text = ASK_TEXT[ask["field"]]
    if ask["field"] == "when" and task.get("category") in life.WORK_CATEGORIES:
        text = ("Which day? It goes on that day's work list.\n"
                "🎙️ e.g. “Wednesday”, “by Thursday”, “any time”.")
    sent = await context.bot.send_message(
        user_id, (f"{note}\n\n" if note else "") + f"{head}\n{esc(text)}", parse_mode="HTML",
        reply_markup=ask_keyboard(task["id"], ask["field"], task))
    ask["msg"] = sent.message_id


def placement(task, store, today_iso):
    """Where the plan put a task, in words."""
    for iso in sorted(d for d in store if d >= today_iso):
        day = store[iso]
        for i in day["items"]:
            if i.get("task_id") == task["id"]:
                return f"{fmt_date(iso)} {i['start']}–{i['end']}"
            if i.get("area") == "side" and task["title"] in i.get("tasks", []):
                return f"{fmt_date(iso)} {i['start']} in side-project time"
        if any(w["task_id"] == task["id"] for w in day.get("work_list", [])):
            return f"{fmt_date(iso)} work list"
    if task.get("day") and task["day"] > max(store, default=""):
        return f"{fmt_date(task['day'])} — it'll show when that week is planned"
    return "⚠️ didn't fit this week — say a shorter length or a day"


async def finish_followups(user_id, context, note=None):
    ask = context.user_data.pop("ask", None)
    if not ask:
        return
    await _clear_ask_buttons(context, user_id, ask)
    tasks = load_tasks(user_id)
    new = [t for t in (_task_by_id(tasks, i) for i in ask["new"]) if t and not t.get("done")]
    if not new:
        return
    make_plan(user_id)
    store = load_days(user_id)
    today_iso = now_local().date().isoformat()
    lines = [f"• {esc(t['title'])} → {esc(placement(t, store, today_iso))}" for t in new]
    await context.bot.send_message(
        user_id, (f"{note}\n\n" if note else "") + "🗓️ <b>Planned</b>\n" + "\n".join(lines) +
        "\n\n<i>/today for today · /plan for the week · to change one, say e.g. “move 2 to Friday” "
        "(numbers are in /list)</i>",
        parse_mode="HTML")


async def answer_followup(user_id, context, text, field_answer=None):
    """Use text (or a tapped value) as the answer to the open question. True if it was one."""
    ask = context.user_data.get("ask")
    if not ask or not ask.get("field"):
        return False
    field = ask["field"]
    if field_answer is None:
        if understand.is_skip_all(text):
            field_answer = ("skipall", None)
        elif understand.is_skip(text):
            field_answer = ("skip", None)
        elif understand.yes_no(text) is False:
            field_answer = ("skipall", None)
        elif understand.looks_like_answer(text):
            fields = understand.parse_answer(text, field, now_local().date())
            if not fields:
                await context.bot.send_message(
                    user_id, f"🤔 Didn't catch that as a {FIELD_LABEL[field]}. "
                    "Try again, tap a button, or say “skip”.")
                return True
            field_answer = ("fields", fields)
        else:
            return False
    kind, fields = field_answer
    cur = str(ask["cur"])
    known = set(ask["known"].get(cur, []))
    if kind == "skipall":
        for tid in [ask["cur"]] + ask["queue"]:
            ask["known"][str(tid)] = list(understand.FIELDS)
        ask["queue"], ask["cur"], ask["field"] = [], None, None
        await finish_followups(user_id, context)
        return True
    note = None
    if kind == "skip":
        known.add(field)
    else:
        tasks = load_tasks(user_id)
        task = _task_by_id(tasks, ask["cur"])
        if task:
            got = apply_fields(task, fields)
            known |= got
            save_tasks(user_id, tasks)
            if text:   # spoken/typed: say what we understood (a tapped button shows it already)
                note = "✓ " + describe_task(task, got).split(" · ", 1)[-1] if got else None
    ask["known"][cur] = sorted(known)
    await ask_next(user_id, context, note)
    return True


async def start_tasks(user_id, context, actions, text=None):
    """Create tasks from add_task actions and queue their follow-up questions."""
    ud = context.user_data
    ask = ud.setdefault("ask", {"queue": [], "cur": None, "field": None, "known": {}, "new": [], "msg": None})
    created = []
    for a in actions:
        tid, known = _create_task(user_id, a["title"], a)
        ask["queue"].append(tid)
        ask["new"].append(tid)
        ask["known"][str(tid)] = sorted(known)
        created.append(tid)
    return created


def undo_keyboard():
    return InlineKeyboardMarkup([[InlineKeyboardButton("↩️ Undo", callback_data="undo")]])


async def run_actions(update, context, actions, text):
    """Carry out what was said: add, schedule, complete, delete, change, run commands, ask Claude."""
    user_id = update.effective_user.id
    msg = update.message
    today = now_local().date()
    adds = [a for a in actions if a["type"] == "add_task"]
    lines, events_added, replan = [], [], False
    done_nums, del_nums = [], []

    created = await start_tasks(user_id, context, adds) if adds else []
    tasks = load_tasks(user_id)
    for tid in created:
        t = _task_by_id(tasks, tid)
        lines.append("➕ " + describe_task(t, context.user_data["ask"]["known"][str(tid)]))

    for a in actions:
        typ = a["type"]
        if typ == "add_event":
            w = a.get("when", {})
            day = w.get("day") or today.isoformat()
            start = w["time"]
            end = a.get("end_time") or life.to_hhmm(min(24 * 60 - 1, life.to_min(start) + a.get("minutes", 60)))
            if end <= start:
                end = life.to_hhmm(min(24 * 60 - 1, life.to_min(start) + 60))
            events = load_events(user_id)
            ev_id = max((e["id"] for e in events), default=0) + 1
            events.append({"id": ev_id, "title": a["title"], "date": day, "start": start, "end": end})
            save_events(user_id, events)
            events_added.append(ev_id)
            lines.append(f"📌 <b>{esc(a['title'])}</b> · {fmt_date(day)} {start}–{end}")
            replan = True
        elif typ == "complete":
            done_nums += a["numbers"]
        elif typ == "delete":
            del_nums += a["numbers"]
        elif typ == "update":
            for n in a["numbers"]:
                if 1 <= n <= len(tasks):
                    t = tasks[n - 1]
                    changed = apply_fields(t, a)
                    if changed:
                        if {"day", "time", "part"} & set(a.get("when") or {}):
                            _forget_today(user_id, t["id"])
                        lines.append(f"✏️ {n}. " + describe_task(t, changed))
                        replan = True
            save_tasks(user_id, tasks)

    if lines:
        context.user_data["undo"] = {"tasks": created, "events": events_added}
        await msg.reply_text("\n".join(lines), parse_mode="HTML",
                             reply_markup=undo_keyboard() if created or events_added else None)
    if done_nums:
        await offer_confirm(msg.reply_text, user_id, context, "done", done_nums, text)
    elif del_nums:
        await offer_confirm(msg.reply_text, user_id, context, "delete", del_nums, text)

    for a in actions:
        if a["type"] == "command":
            await run_command(update, context, a["command"])
        elif a["type"] == "question":
            await coach_answer(msg, user_id, a["question"][:MAX_QUESTION_CHARS])
    if any(a["type"] == "journal" for a in actions):
        await journal_entry(msg, user_id, text)

    if created or context.user_data.get("ask", {}).get("field"):
        await ask_next(user_id, context)
    elif replan:
        make_plan(user_id)
        await msg.reply_text("🗓️ Plan updated — /today or /plan to see it.")
    if not (lines or done_nums or del_nums or any(a["type"] in ("command", "question", "journal") for a in actions)):
        await msg.reply_text("🤷 I didn't catch a task or a command in that. Try again, or /faq voice "
                             "for what you can say.")


async def run_command(update, context, cmd):
    user_id = update.effective_user.id
    simple = {"list": cmd_list, "today": cmd_today, "now": cmd_now, "plan": cmd_plan,
              "review": cmd_review, "help": cmd_faq}
    if cmd in simple:
        await simple[cmd](update, context)
    elif cmd == "plan_next":
        plan = make_plan(user_id, life.next_monday(now_local().date()))
        await reply_long(update.message.reply_text, format_plan(user_id, plan))
    elif cmd in ("briefs_on", "briefs_off"):
        lf = load_life(user_id)
        lf["briefs_on"] = cmd == "briefs_on"
        save_life(user_id, lf)
        schedule_user_jobs(context.application.job_queue, user_id)
        await update.message.reply_text("🔔 Briefs are on." if lf["briefs_on"] else "🔕 Briefs are off.")


def parse_context(user_id):
    now = now_local()
    today = now.date()
    tasks = load_tasks(user_id)[:150]
    return {
        "now": now.strftime("%A %Y-%m-%d %H:%M ") + str(_user_tz.get() or TZ),
        "dates": ", ".join((today + timedelta(days=i)).strftime("%a %Y-%m-%d") for i in range(14)),
        "tasks": "\n".join(f"{n}. {t['title']}" + (" (done)" if t.get("done") else "")
                           for n, t in enumerate(tasks, 1)),
    }


async def process_input(update, context, text):
    """One entry point for everything the user says or types."""
    user_id = update.effective_user.id
    register_user(user_id)
    msg = update.message
    text = (text or "").strip()
    if not text:
        return
    ud = context.user_data
    today = now_local().date()
    adding = is_adding(ud)
    ud.pop("adding_until", None)

    # 0. the journal: never let a hard moment turn into a task
    if journal.is_crisis(text):
        ud.pop("journal_until", None)
        await journal_entry(msg, user_id, text)
        return
    if ud.get("journal_until") and now_local() <= ud["journal_until"]:
        ud.pop("journal_until")
        await journal_entry(msg, user_id, journal.strip_prefix(text) or text)
        return
    ud.pop("journal_until", None)
    if jcmd := journal.command(text):
        await run_journal(msg, user_id, ud, jcmd)
        return
    if said := journal.strip_prefix(text):
        await journal_entry(msg, user_id, said)
        return

    # after ➕ Add this is a new task, whatever else is open; only a clear answer ("high") still counts as
    # one. Not for the type question: "Review emails" and "Call home" look like answers to that.
    if adding and not (answers_open_question(ud, text) and ud["ask"]["field"] != "category"):
        await add_from_text(update, context, text)
        return

    # 1. a yes/no we're waiting for
    if ud.get("confirm") and (yn := understand.yes_no(text)) is not None:
        await resolve_confirm(msg.reply_text, user_id, context, "yes" if yn else "no")
        return
    ud.pop("confirm", None)

    # 2. an answer to a follow-up question
    if await answer_followup(user_id, context, text):
        return

    # 3. things we can understand without Claude
    if cmd := understand.parse_command(text):
        await run_command(update, context, cmd)
        return
    if nums := voice.parse_done_numbers(text):
        await offer_confirm(msg.reply_text, user_id, context, "done", nums, text)
        return
    if nums := voice.parse_delete_numbers(text):
        await offer_confirm(msg.reply_text, user_id, context, "delete", nums, text)
        return
    if upd := understand.parse_update(text, today):
        n, fields = upd
        await run_actions(update, context, [{"type": "update", "numbers": [n], **fields}], text)
        return
    if len(text.split()) <= 3 and (understand.yes_no(text) is not None or understand.is_skip(text)
                                   or understand.is_skip_all(text)):
        await msg.reply_text("There's nothing waiting for an answer right now. "
                             "Say a task, or “show my list”.")
        return

    # 4. Claude for anything longer; simple rules otherwise
    actions = await claude_actions(user_id, text)
    if actions is None and journal.sounds_like_feeling(text):
        await journal_entry(msg, user_id, text)
        return
    if actions is None:
        actions = understand.local_actions(text, today, voice.split_tasks)
    await run_actions(update, context, actions, text)


async def claude_actions(user_id, text):
    """What Claude understood in a longer message, or None (too short, not allowed, not reachable)."""
    if len(text.split()) < 4 or not ai_allowed(user_id, "parse"):
        return None
    raw = await coach.parse_request(text, parse_context(user_id))
    if raw is None:
        return None
    return understand.clean_ai_actions(raw, len(load_tasks(user_id)), now_local().date())


async def add_from_text(update, context, text):
    """The message after ➕ Add: always becomes a task or event, unless it's a cancel or a hard moment."""
    if re.fullmatch(r"(?:no|nope|cancel|stop|skip|nothing|never ?mind|forget it)[\s.!]*", text, re.I):
        await update.message.reply_text("OK, nothing added.")
        return
    actions = await claude_actions(update.effective_user.id, text)
    if actions is None and journal.sounds_like_feeling(text):
        await journal_entry(update.message, update.effective_user.id, text)
        return
    if not any(a["type"] in ("add_task", "add_event", "journal") for a in actions or []):
        actions = (understand.local_actions(text, now_local().date(), voice.split_tasks)
                   or [{"type": "add_task", "title": text[:200]}])
    await run_actions(update, context, actions, text)


# ─── CLAUDE ACCESS ────────────────────────────────────────────────────────────

_ai_usage = defaultdict(int)   # (user_id, date, kind) → Claude calls today


def ai_allowed(user_id, kind="coach"):
    """True (and counts one call) if this user may use Claude right now.

    kind 'coach' (briefs, reviews, questions), 'parse' (understanding voice notes) and 'journal' have separate limits.
    """
    if user_id not in AI_USERS:
        return False
    # the server's date on purpose: changing time zone must not reset the limit
    key = (user_id, datetime.now().date(), kind)
    limit = {"coach": AI_DAILY_LIMIT, "parse": AI_PARSE_DAILY_LIMIT, "journal": AI_JOURNAL_DAILY_LIMIT}[kind]
    if _ai_usage[key] >= limit:
        logger.warning("Claude daily %s limit reached for %s", kind, user_id)
        return False
    _ai_usage[key] += 1
    return True


AI_DENIED = ("Claude coaching isn't switched on for your account, or today's limit is used up. "
             "Everything else works as normal.")


# ─── LIFE PLANNER ─────────────────────────────────────────────────────────────

TZ          = ZoneInfo(os.environ.get("PLANNER_TZ", "Europe/London"))
STATUS_MARK = {None: "⬜", "done": "✅", "partial": "🌓", "skipped": "❌"}
STATUS_NEXT = {None: "done", "done": "partial", "partial": "skipped", "skipped": None}
RATING_MARK = {"worked": "✅", "partly": "🌓", "didnt": "❌"}
FIXED_EMOJI = {"work": "💼", "routine": "🔁"}
KEEP_DAYS   = 70


# The time zone of the user being served. Set by use_tz() before each update and in each job;
# a job that loops over users must call use_tz() for every one of them.
_user_tz = contextvars.ContextVar("user_tz", default=None)


def user_tz(user_id):
    """The user's own zone, or the server's (PLANNER_TZ) if they haven't picked one."""
    try:
        return ZoneInfo(load_config(user_id)["tz"])
    except (KeyError, TypeError, ValueError, OSError):     # ZoneInfoNotFoundError is a KeyError
        return TZ


def use_tz(user_id):
    _user_tz.set(user_tz(user_id))


async def use_sender_tz(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Runs before every other handler."""
    if update.effective_user:
        use_tz(update.effective_user.id)


def now_local():
    """The current user's wall-clock time."""
    return datetime.now(_user_tz.get() or TZ).replace(tzinfo=None)


def ptb_day(weekday):
    """Python weekday (0=Mon) → PTB run_daily day (0=Sun)."""
    return (weekday + 1) % 7


def esc(s):
    return html.escape(str(s), quote=False)


def load_life(user_id):
    return life.merge_life(load_config(user_id).get("life"))


def save_life(user_id, lf):
    cfg = load_config(user_id)
    cfg["life"] = lf
    save_config(user_id, cfg)


def load_days(user_id):
    path = _path(user_id, "days")
    return json.load(open(path)) if os.path.exists(path) else {}


def save_days(user_id, days):
    cutoff = (now_local().date() - timedelta(days=KEEP_DAYS)).isoformat()
    days = {k: v for k, v in days.items() if k >= cutoff}
    _atomic_write(_path(user_id, "days"), days, indent=1, ensure_ascii=False)


def load_reviews(user_id):
    path = _path(user_id, "reviews")
    return json.load(open(path)) if os.path.exists(path) else []


def save_reviews(user_id, reviews):
    _atomic_write(_path(user_id, "reviews"), reviews[-26:], indent=1, ensure_ascii=False)


def make_plan(user_id, start=None):
    """Plan 7 days from `start` (default: from now) and store them, keeping recorded progress."""
    now   = now_local()
    start = start or now.date()
    store = load_days(user_id)
    today = now.date().isoformat()
    tasks = load_tasks(user_id)
    todo  = {t["id"] for t in tasks if not t.get("done")}
    kept  = [i for i in store.get(today, {}).get("items", [])
             if i["kind"] in ("area", "task")
             and (i.get("status") or (i.get("started") and (i["kind"] == "area" or i.get("task_id") in todo)))
             ] if start == now.date() else []
    plan  = life.build_plan(start, load_life(user_id), tasks,
                            load_events(user_id), now=now, kept=kept)
    for day in plan["days"]:
        old = store.get(day["date"])
        if old and day["date"] == today:
            # keep what already happened today, with its status; re-plan the rest
            now_hm  = now.strftime("%H:%M")
            by_slot = {(i["title"], i["start"]): i for i in old["items"]}
            for i in day["items"]:
                prev = by_slot.get((i["title"], i["start"]))
                if prev:
                    i["status"] = prev.get("status")
                    if prev.get("started"):
                        i["started"] = prev["started"]
            seen = {(i["title"], i["start"]) for i in day["items"]}
            day["items"] += [i for i in old["items"]
                             if i["end"] <= now_hm and (i["title"], i["start"]) not in seen]
            day["items"].sort(key=lambda i: i["start"])
            for n, i in enumerate(day["items"]):
                i["id"] = f"{n}"
        elif old and day["date"] < today:
            continue
        else:
            for n, i in enumerate(day["items"]):
                i["id"] = f"{n}"
        store[day["date"]] = day
    save_days(user_id, store)
    save_schedule(user_id, {"start": plan["start"], "overflow": plan["overflow"],
                            "generated": now.isoformat(timespec="minutes")})
    return plan


def get_day(user_id, day_date, create=True):
    day = load_days(user_id).get(day_date.isoformat())
    if day is None and create:
        make_plan(user_id)
        day = load_days(user_id).get(day_date.isoformat())
    return day


def week_days(user_id, monday):
    store = load_days(user_id)
    return [store[d] for d in ((monday + timedelta(days=i)).isoformat() for i in range(7)) if d in store]


def item_emoji(item, lf):
    if item["kind"] == "area":
        return lf["areas"].get(item["area"], {}).get("emoji", "•")
    if item["kind"] == "fixed":
        return FIXED_EMOJI.get(item["area"], "🔁")
    if item["kind"] == "event":
        return "📌"
    return "🏠"


def done_task_ids(user_id):
    return {t["id"] for t in load_tasks(user_id) if t.get("done")}


def fmt_day(day, lf, title=None, from_time=None, done_ids=frozenset()):
    d = date.fromisoformat(day["date"])
    lines = [f"<b>{esc(title or d.strftime('%A %-d %b'))}</b>"]
    for i in day["items"]:
        if from_time and i["end"] <= from_time:
            continue
        mark = f"{STATUS_MARK[i['status']]} " if i.get("status") else ""
        line = f"{mark}{item_emoji(i, lf)} <code>{i['start']}–{i['end']}</code> {esc(i['title'])}"
        if i.get("tasks"):
            line += " → " + esc(", ".join(i["tasks"]))
        lines.append(line)
        if i["kind"] == "fixed" and i["area"] == "work" and day.get("work_list"):
            for w in day["work_list"]:
                tick = "✅" if w["task_id"] in done_ids else PRIORITY_EMOJI.get(w["priority"], "🟡")
                lines.append(f"      {tick} {esc(w['title'])} <i>({fmt_duration(w['minutes'])})</i>")
    return "\n".join(lines)


def day_keyboard(day, user_id):
    """Tap an item to cycle ⬜ → ✅ done → 🌓 partly → ❌ skipped. Work-list rows tick the task."""
    rows = []
    done_ids = done_task_ids(user_id)
    for i in day["items"]:
        if i["kind"] == "fixed" and i["area"] == "work":
            for w in day.get("work_list", []):
                mark = "✅" if w["task_id"] in done_ids else "⬜"
                label = f"{mark} 💼 {w['title']}"
                rows.append([InlineKeyboardButton(label[:60], callback_data=f"wl:{day['date']}:{w['task_id']}")])
            continue
        label = f"{STATUS_MARK[i.get('status')]} {i['start']} {i['title']}"
        rows.append([InlineKeyboardButton(label[:60], callback_data=f"mk:{day['date']}:{i['id']}")])
    return InlineKeyboardMarkup(rows) if rows else None


async def reply_long(reply_fn, text, **kw):
    """Send HTML text, splitting on blank lines to stay under Telegram's 4096-char limit."""
    chunks, cur = [], ""
    for part in text.split("\n\n"):
        if len(cur) + len(part) + 2 > 4000 and cur:
            chunks.append(cur)
            cur = part
        else:
            cur = f"{cur}\n\n{part}" if cur else part
    chunks.append(cur)
    for n, c in enumerate(chunks):
        extra = kw if n == len(chunks) - 1 else {}
        await reply_fn(c, parse_mode="HTML", **extra)


def format_plan(user_id, plan):
    lf = load_life(user_id)
    done_ids = done_task_ids(user_id)
    store = load_days(user_id)
    parts = ["🗓️ <b>Your plan</b>"]
    for d in plan["days"]:
        parts.append(fmt_day(store.get(d["date"], d), lf, done_ids=done_ids))
    if plan["overflow"]:
        parts.append("⚠️ <b>Didn't fit:</b>\n" + "\n".join(f"  • {esc(o)}" for o in plan["overflow"])
                     + "\n<i>Trim /areas targets, shorten tasks, or move fixed blocks (/fixed).</i>")
    parts.append("<i>/today to tick things off · /now for what's next · /review at the end of the week</i>")
    return "\n\n".join(parts)


async def cmd_plan(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    start = None
    if context.args and context.args[0].lower() in ("next", "nextweek"):
        start = life.next_monday(now_local().date())
    plan = make_plan(user_id, start)
    await reply_long(update.message.reply_text, format_plan(user_id, plan))
    if not load_life(user_id).get("briefs_on"):
        await update.message.reply_text(
            "Tip: /briefs on sends a morning, afternoon and evening check-in with coaching from Claude."
        )


async def cmd_today(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    day = get_day(user_id, now_local().date())
    await update.message.reply_text(
        fmt_day(day, load_life(user_id), "Today", done_ids=done_task_ids(user_id)) + "\n\n<i>Tap to mark: ✅ done · 🌓 partly · ❌ skipped</i>",
        parse_mode="HTML", reply_markup=day_keyboard(day, user_id),
    )


async def cmd_now(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    now = now_local()
    day = get_day(user_id, now.date())
    lf  = load_life(user_id)
    hm  = now.strftime("%H:%M")
    todo_items = [i for i in day["items"] if i.get("status") not in ("done", "skipped")]
    cur = next((i for i in todo_items if i["start"] <= hm < i["end"]), None)
    nxt = next((i for i in todo_items if i["start"] > hm), None)
    lines = []
    if cur:
        lines.append(f"▶️ <b>Now:</b> {item_emoji(cur, lf)} {esc(cur['title'])} (until {cur['end']})")
        if cur["kind"] == "fixed" and cur["area"] == "work":
            done_ids = done_task_ids(user_id)
            todo = [w for w in day.get("work_list", []) if w["task_id"] not in done_ids]
            if todo:
                lines.append("Pick one: " + " · ".join(esc(w["title"]) for w in todo[:3]))
        if cur.get("tasks"):
            lines.append("Focus: " + esc(", ".join(cur["tasks"])))
    else:
        lines.append("▶️ <b>Now:</b> free time — rest, or knock out something small.")
    if nxt:
        mins = life.to_min(nxt["start"]) - (now.hour * 60 + now.minute)
        lines.append(f"⏭ <b>Next:</b> {item_emoji(nxt, lf)} {esc(nxt['title'])} at {nxt['start']} (in {fmt_duration(mins)})")
    else:
        lines.append("⏭ Nothing else planned today.")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


# ── settings: areas, fixed blocks, briefs ────────────────────────────────────

def fmt_areas(lf):
    lines = ["🎯 <b>Life areas</b> (weekly targets)\n"]
    for k, a in lf["areas"].items():
        lines.append(f"{a['emoji']} <b>{esc(a['label'])}</b> <code>{k}</code>: {a['hours']}h/week, "
                     f"{fmt_duration(a['block'])} blocks, {a['when']}")
    lines.append("\nChange: <code>/area exercise hours 4</code> · <code>/area side block 60</code> · "
                 "<code>/area partner when evening</code>\n"
                 f"When: {', '.join(life.WHEN_CHOICES)}\n"
                 "Add: <code>/area add reading 2 📚 Reading</code> · Remove: <code>/area del reading</code>")
    return "\n".join(lines)


async def cmd_areas(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register_user(update.effective_user.id)
    await update.message.reply_text(fmt_areas(load_life(update.effective_user.id)), parse_mode="HTML")


def apply_area_change(lf, key, field, value):
    """Validate and apply one area change. Returns a confirmation or raises ValueError."""
    if key not in lf["areas"]:
        raise ValueError(f"No area called '{key}'. See /areas.")
    a = lf["areas"][key]
    if field == "hours":
        v = float(value)
        if not 0 <= v <= 40:
            raise ValueError("Hours must be 0–40 per week.")
        a["hours"] = int(v) if v == int(v) else v
        return f"{a['emoji']} {a['label']}: {a['hours']}h/week"
    if field == "block":
        v = int(float(value))
        if not 15 <= v <= 240:
            raise ValueError("Block length must be 15–240 minutes.")
        a["block"] = v
        return f"{a['emoji']} {a['label']}: {fmt_duration(v)} blocks"
    if field == "when":
        if value not in life.WHEN_CHOICES:
            raise ValueError(f"When must be one of: {', '.join(life.WHEN_CHOICES)}")
        a["when"] = value
        return f"{a['emoji']} {a['label']}: {value}"
    raise ValueError("Field must be hours, block or when.")


async def cmd_area(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    args = context.args
    lf = load_life(user_id)
    try:
        if len(args) >= 4 and args[0] == "add":
            key, hours, emoji, label = args[1].lower(), float(args[2]), args[3], " ".join(args[4:]) or args[1]
            lf["areas"][key] = {"label": label, "emoji": emoji, "hours": 0, "block": 60, "when": "any"}
            msg = apply_area_change(lf, key, "hours", hours)
        elif len(args) == 2 and args[0] == "del":
            if lf["areas"].pop(args[1].lower(), None) is None:
                raise ValueError(f"No area called '{args[1]}'.")
            msg = f"Removed {args[1]}"
        elif len(args) == 3:
            msg = apply_area_change(lf, args[0].lower(), args[1].lower(), args[2].lower())
        else:
            await update.message.reply_text(fmt_areas(lf), parse_mode="HTML")
            return
    except ValueError as e:
        await update.message.reply_text(f"⚠️ {e}")
        return
    save_life(user_id, lf)
    await update.message.reply_text(f"✅ {msg}\n/plan to rebuild your week with it.")


def fmt_fixed(lf):
    lines = ["📌 <b>Fixed blocks</b> (planned around)\n"]
    for n, f in enumerate(lf["fixed"], 1):
        lines.append(f"{n}. {FIXED_EMOJI.get(f['area'], '🔁')} {esc(f['name'])}: "
                     f"{life.fmt_days(f['days'])} {f['start']}–{f['end']}")
    lines.append("\nAdd: <code>/fixed add weekdays 08:30 16:30 Work</code>\n"
                 "<code>/fixed add mon,wed 19:00 20:00 Football</code>\n"
                 "Remove: <code>/fixed del 2</code>\n"
                 "Days: daily, weekdays, weekend, mon-fri, tue,thu")
    return "\n".join(lines)


async def cmd_fixed(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    args = context.args
    lf = load_life(user_id)
    try:
        if len(args) >= 5 and args[0] == "add":
            days = life.parse_days(args[1])
            for t in args[2:4]:
                datetime.strptime(t, "%H:%M")
            if args[3] <= args[2]:
                raise ValueError("End must be after start.")
            name = " ".join(args[4:])
            area = "work" if name.lower().startswith("work") else "routine"
            lf["fixed"].append({"name": name, "area": area, "days": days, "start": args[2], "end": args[3]})
            msg = f"Added {name}: {life.fmt_days(days)} {args[2]}–{args[3]}"
        elif len(args) == 2 and args[0] == "del":
            removed = lf["fixed"].pop(int(args[1]) - 1)
            msg = f"Removed {removed['name']}"
        else:
            await update.message.reply_text(fmt_fixed(lf), parse_mode="HTML")
            return
    except (ValueError, IndexError) as e:
        await update.message.reply_text(f"⚠️ {e or 'Invalid input'}\n\n" + fmt_fixed(lf).split("\n\n", 1)[1],
                                        parse_mode="HTML")
        return
    save_life(user_id, lf)
    await update.message.reply_text(f"✅ {msg}\n/plan to rebuild your week with it.")


async def cmd_briefs(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    lf, args = load_life(user_id), context.args
    try:
        if len(args) == 1 and args[0] in ("on", "off"):
            lf["briefs_on"] = args[0] == "on"
        elif len(args) == 2 and args[0] in lf["briefs"]:
            datetime.strptime(args[1], "%H:%M")
            lf["briefs"][args[0]] = args[1]
        elif len(args) == 3 and args[0] == "review":
            lf["review"] = {"day": life.parse_days(args[1])[0], "time": args[2]}
            datetime.strptime(args[2], "%H:%M")
        elif args:
            raise ValueError
    except (ValueError, IndexError):
        await update.message.reply_text("⚠️ Couldn't read that. See /briefs for examples.")
        return
    if args:
        save_life(user_id, lf)
        schedule_user_jobs(context.application.job_queue, user_id)
    b = lf["briefs"]
    state = "ON" if lf.get("briefs_on") else "OFF"
    await update.message.reply_text(
        f"🔔 <b>Daily briefs: {state}</b>\n"
        f"☀️ Morning {b['morning']} · 🌤 Afternoon {b['afternoon']} · 🌙 Evening {b['evening']}\n"
        f"🧭 Weekly review: {life.DAY_ABBR[lf['review']['day']]} {lf['review']['time']}\n"
        f"⏰ Block nudges: {nudge_state(lf)} · /nudges\n\n"
        "<code>/briefs on</code> · <code>/briefs off</code> · <code>/briefs morning 07:15</code>\n"
        "<code>/briefs review sun 18:00</code>",
        parse_mode="HTML",
    )


# ── daily briefs ─────────────────────────────────────────────────────────────

def recent_stats(user_id, days=7):
    today = now_local().date()
    store = load_days(user_id)
    recent = [store[d] for d in ((today - timedelta(days=i)).isoformat() for i in range(1, days + 1)) if d in store]
    return life.week_stats({"days": recent})


def brief_context(user_id, day, kind):
    now = now_local()
    tasks = load_tasks(user_id)
    done_ids = {t["id"] for t in tasks if t.get("done")}
    return {
        "brief": kind,
        "now": now.strftime("%A %H:%M"),
        "today": [{"time": f"{i['start']}-{i['end']}", "what": i["title"], "kind": i["kind"],
                   "area": i["area"], "status": i.get("status"), "tasks": i.get("tasks", [])}
                  for i in day["items"]],
        "work_list": [{"title": w["title"], "minutes": w["minutes"], "priority": w["priority"],
                       "done": w["task_id"] in done_ids} for w in day.get("work_list", [])],
        "overdue_tasks": [t["title"] for t in tasks if not t.get("done") and t.get("deadline")
                          and t["deadline"] < now.date().isoformat()],
        "last_7_days": recent_stats(user_id),
        "latest_review_suggestions": [s["text"] for s in
                                      ((load_reviews(user_id) or [{}])[-1].get("result") or {}).get("suggestions", [])],
    }


async def send_brief(context: ContextTypes.DEFAULT_TYPE):
    user_id, kind = context.job.data
    use_tz(user_id)
    try:
        now = now_local()
        lf  = load_life(user_id)
        day = get_day(user_id, now.date())
        done_ids = done_task_ids(user_id)
        kb = None
        if kind == "morning":
            text = "☀️ <b>Good morning!</b> Here's today:\n\n" + fmt_day(day, lf, "Today", done_ids=done_ids)
        elif kind == "afternoon":
            text = ("🌤 <b>Afternoon check-in</b>\n\n" + fmt_day(day, lf, "Rest of today", from_time=now.strftime("%H:%M"), done_ids=done_ids)
                    + "\n\n<i>Tap what you've done so far:</i>")
            kb = day_keyboard(day, user_id)
        else:
            tomorrow = get_day(user_id, now.date() + timedelta(days=1))
            text = "🌙 <b>How did today go?</b> Tap each block: ✅ done · 🌓 partly · ❌ skipped"
            if tomorrow:
                text += "\n\n" + fmt_day(tomorrow, lf, "Tomorrow", done_ids=done_ids)
            kb = day_keyboard(day, user_id)
        note = await coach.brief_note(kind, brief_context(user_id, day, kind)) if ai_allowed(user_id) else None
        if note:
            text += "\n\n💬 " + esc(note)
        await context.bot.send_message(chat_id=user_id, text=text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        logger.exception("Brief %s failed for %s", kind, user_id)


def schedule_user_jobs(job_queue, user_id):
    for job in job_queue.jobs():
        if job.name and job.name.startswith(f"u{user_id}:"):
            job.schedule_removal()
    lf = load_life(user_id)
    if not lf.get("briefs_on"):
        return
    tz = user_tz(user_id)
    for kind, hm in lf["briefs"].items():
        h, m = map(int, hm.split(":"))
        job_queue.run_daily(send_brief, time=dtime(h, m, tzinfo=tz), data=(user_id, kind),
                            name=f"u{user_id}:brief:{kind}")
    h, m = map(int, lf["review"]["time"].split(":"))
    job_queue.run_daily(review_job, time=dtime(h, m, tzinfo=tz), days=(ptb_day(lf["review"]["day"]),),
                        data=user_id, name=f"u{user_id}:review")


# ── block nudges ─────────────────────────────────────────────────────────────
# One job for everyone looks at the saved plans; see nudges.py for why.

NUDGE_EVERY = 30   # seconds


def load_ledger(user_id):
    path = _path(user_id, "nudges")
    return nudges.clean_ledger(json.load(open(path)) if os.path.exists(path) else {}, now_local().date())


def save_ledger(user_id, ledger):
    _atomic_write(_path(user_id, "nudges"), ledger, indent=1)


def nudge_state(lf):
    return f"on, {nudges.lead(lf)} min before" if nudges.enabled(lf) else "off"


def nudge_keyboard(k, snooze=True):
    row = [InlineKeyboardButton("❌ Skip", callback_data=f"ng:skip:{k}")]
    if snooze:
        row.insert(0, InlineKeyboardButton(f"💤 Snooze {nudges.SNOOZE_MINUTES} min", callback_data=f"ng:snooze:{k}"))
    return InlineKeyboardMarkup([[InlineKeyboardButton("▶️ Start", callback_data=f"ng:start:{k}")], row])


def fmt_nudge(item, iso, lf, now, tasks):
    mins = math.ceil((nudges.at(iso, item["start"]) - now).total_seconds() / 60)
    when = f"in {mins} min ({item['start']})" if mins > 0 else f"now (until {item['end']})"
    text = f"⏰ {item_emoji(item, lf)} <b>{esc(item['title'])}</b> {when}"
    if todo := nudges.open_titles(item, tasks):
        text += f"\n→ {esc(todo[0])}"
    return text


async def nudge_tick(context: ContextTypes.DEFAULT_TYPE):
    for user_id in get_all_users():
        try:
            use_tz(user_id)
            await send_nudges(context.bot, user_id)
        except Exception:
            logger.exception("Nudges failed for %s", user_id)


async def send_nudges(bot, user_id):
    lf = load_life(user_id)
    if not nudges.enabled(lf):
        return
    now = now_local()
    get_day(user_id, now.date())        # makes today's plan if there is none yet
    tasks, events = load_tasks(user_id), load_events(user_id)
    before = load_ledger(user_id)
    ledger = {"sent": list(before["sent"]), "snooze": dict(before["snooze"])}
    due = nudges.due(load_days(user_id), ledger, now, nudges.lead(lf),
                     lambda iso, item: nudges.still_planned(iso, item, tasks, events, lf))
    if ledger != before:
        save_ledger(user_id, ledger)    # before sending: a crash must not cause a second nudge
    for k, iso, item in due:
        try:
            await bot.send_message(chat_id=user_id, text=fmt_nudge(item, iso, lf, now, tasks), parse_mode="HTML",
                                   reply_markup=nudge_keyboard(k))
        except Exception as e:
            logger.warning("Nudge not sent to %s: %s", user_id, type(e).__name__)
            # try again only if it surely wasn't delivered (a timeout may have been)
            if isinstance(e, NetworkError) and not isinstance(e, (TimedOut, BadRequest)):
                ledger = load_ledger(user_id)
                if nudges.at(iso, item["start"]) > now:
                    ledger["sent"] = [x for x in ledger["sent"] if x != k]
                else:                   # it was a snooze
                    ledger["snooze"][k] = {"until": now.isoformat(), "title": item["title"], "kind": item["kind"]}
                save_ledger(user_id, ledger)


async def edit_quietly(query, text, kb=None):
    """Edit the tapped message; a second tap that changes nothing is fine."""
    try:
        await query.edit_message_text(text, parse_mode="HTML", reply_markup=kb)
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            raise


def start_block(user_id, k):
    """Remember that a block was started: no more nudges, and a re-plan leaves it in place."""
    store = load_days(user_id)
    _, item = nudges.find(store, k)
    if item and nudges.is_open(item):
        item["started"] = now_local().strftime("%H:%M")
        save_days(user_id, store)
    _drop_snooze(user_id, k)


def _drop_snooze(user_id, k):
    ledger = load_ledger(user_id)
    if ledger["snooze"].pop(k, None):
        save_ledger(user_id, ledger)


def first_step(user_id, item, day):
    """(what exactly, tiny step) for a block, from its task or today's work list. No Claude."""
    title = (nudges.open_titles(item, load_tasks(user_id)) or [item["title"]])[0]
    if item["kind"] == "fixed" and item["area"] == "work":
        done_ids = done_task_ids(user_id)
        title = next((w["title"] for w in day.get("work_list", []) if w["task_id"] not in done_ids), title)
    return title, nudges.tiny_step(title, item["area"])


async def nudge_callback(query, user_id, data):
    _, act, k = data.split(":", 2)
    if act == "set":
        lf = load_life(user_id)
        if k in ("on", "off"):
            lf["nudges_on"] = k == "on"
        else:
            lf["nudges_on"], lf["nudge_lead"] = True, nudges.parse_lead(k)
        save_life(user_id, lf)
        await edit_quietly(query, fmt_nudge_settings(lf), nudge_settings_keyboard(lf))
        return
    store = load_days(user_id)
    iso, item = nudges.find(store, k)
    if not item:
        await edit_quietly(query, "That block moved or left your plan. /today shows the latest.")
        return
    name = f"<b>{esc(item['title'])}</b>"
    if act == "undo" and item.get("status") in (None, "skipped"):
        item["status"] = None
        save_days(user_id, store)
        await edit_quietly(query, f"↩️ {name} is back on.", nudge_keyboard(k))
    elif item.get("status"):
        await edit_quietly(query, f"{STATUS_MARK[item['status']]} {name} is already marked.")
    elif act == "start":
        start_block(user_id, k)
        title, step = first_step(user_id, item, store[iso])
        focus = f"\n→ {esc(title)}" if title != item["title"] else ""
        await edit_quietly(query, f"▶️ {name} — go!{focus}\n👣 {esc(step)}")
    elif act == "skip":
        item["status"] = "skipped"
        save_days(user_id, store)
        _drop_snooze(user_id, k)
        await edit_quietly(query, f"❌ Skipped {name}. No guilt.", InlineKeyboardMarkup(
            [[InlineKeyboardButton("↩️ Undo", callback_data=f"ng:undo:{k}")]]))
    elif act == "snooze":
        ledger = load_ledger(user_id)
        until = nudges.snooze(ledger, k, item, now_local())
        if until:
            save_ledger(user_id, ledger)
            await edit_quietly(query, f"💤 {name} — back at {until.strftime('%H:%M')}.")
        else:
            await edit_quietly(query, f"{name} ends at {item['end']}, too soon to snooze. Start or skip?",
                               nudge_keyboard(k, snooze=False))


def fmt_nudge_settings(lf):
    return (f"⏰ <b>Block nudges: {nudge_state(lf)}</b>\n"
            "A reminder before each block in today's plan.\n"
            "Tap below, or <code>/nudges 7</code> for another time (1–60 min).")


def nudge_settings_keyboard(lf):
    toggle = ("🔕 Turn off", "off") if nudges.enabled(lf) else ("🔔 Turn on", "on")
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(toggle[0], callback_data=f"ng:set:{toggle[1]}")],
        [InlineKeyboardButton(f"{n} min", callback_data=f"ng:set:{n}") for n in (2, 5, 10, 15)],
    ])


async def cmd_nudges(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    lf, arg = load_life(user_id), " ".join(context.args or []).lower()
    if arg in ("on", "off"):
        lf["nudges_on"] = arg == "on"
    elif arg:
        try:
            lf["nudge_lead"] = nudges.parse_lead(arg)
        except ValueError:
            await update.message.reply_text("⚠️ Try /nudges on, /nudges off or /nudges 10 (1–60 minutes).")
            return
    if arg:
        save_life(user_id, lf)
    await update.message.reply_text(fmt_nudge_settings(lf), parse_mode="HTML",
                                    reply_markup=nudge_settings_keyboard(lf))


# ── reply keyboard ───────────────────────────────────────────────────────────

KB_NOW, KB_TODAY, KB_ADD, KB_STUCK = "▶️ What now", "📅 Today", "➕ Add", "🆘 I'm stuck"
ADD_MINUTES = 10    # how long ➕ Add waits for the task


def main_keyboard():
    return ReplyKeyboardMarkup([[KeyboardButton(KB_NOW), KeyboardButton(KB_TODAY)],
                                [KeyboardButton(KB_ADD), KeyboardButton(KB_STUCK)]],
                               resize_keyboard=True, is_persistent=True)


def _keyboards_path():
    return os.path.join(os.path.dirname(_users_path()), "keyboards.json")


def has_keyboard(user_id):
    path = _keyboards_path()
    return os.path.exists(path) and user_id in json.load(open(path))


def mark_keyboard_given(user_id):
    path = _keyboards_path()
    users = json.load(open(path)) if os.path.exists(path) else []
    if user_id not in users:
        _atomic_write(path, users + [user_id])


async def offer_keyboard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Runs after every update: gives people who joined before the keyboard existed theirs, once."""
    if not (update.message or update.callback_query) or not update.effective_user:
        return
    if not update.effective_chat or update.effective_chat.type != "private":
        return
    user_id = update.effective_user.id
    if has_keyboard(user_id) or (context.user_data.get("ob") and is_new_user(user_id)):
        return
    try:
        await context.bot.send_message(chat_id=user_id, text="⌨️ New quick buttons below. Can't start? Tap I'm stuck.",
                                       reply_markup=main_keyboard())
    except Exception as e:
        logger.warning("Keyboard not sent to %s: %s", user_id, type(e).__name__)
        return
    mark_keyboard_given(user_id)


def is_adding(ud):
    return bool(ud.get("adding_until")) and now_local() <= ud["adding_until"]


def is_reflection(ud, text):
    """True if this message is the weekly-review reflection we asked for."""
    if ud.get("awaiting") != "reflection" or is_adding(ud):
        return False
    return not answers_open_question(ud, text)


def answers_open_question(ud, text):
    """True if text is nothing but an answer to the follow-up question that's open."""
    field = (ud.get("ask") or {}).get("field")
    return bool(field and text and understand.looks_like_answer(text)
                and field in understand.parse_answer(text, field, now_local().date()))


async def end_add(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """A /command after ➕ Add: the next message isn't the task any more."""
    if context.user_data:
        context.user_data.pop("adding_until", None)


async def press_add(update, context):
    context.user_data.pop("journal_until", None)
    context.user_data["adding_until"] = now_local() + timedelta(minutes=ADD_MINUTES)
    await update.message.reply_text("➕ What's the task? Type it or hold 🎙️.")


async def keyboard_press(update, context, label):
    context.user_data.pop("adding_until", None)
    await KB_ACTIONS[label](update, context)


# ── I'm stuck: one thing, one tiny step ──────────────────────────────────────

def stuck_options(user_id):
    """What could be done now, best first: the current block, the next ones, then open tasks."""
    now = now_local()
    iso, hm = now.date().isoformat(), now.strftime("%H:%M")
    day = get_day(user_id, now.date()) or {"items": []}
    lf, tasks, events = load_life(user_id), load_tasks(user_id), load_events(user_id)
    open_tasks = {t["id"]: t for t in tasks if not t.get("done")}
    out = []

    def add(ref, title, area, where):
        if title not in {o["title"] for o in out}:
            out.append({"ref": ref, "title": title, "where": where, "step": nudges.tiny_step(title, area)})

    for i in day["items"]:
        if i["end"] <= hm or i.get("status") or not nudges.still_planned(iso, i, tasks, events, lf):
            continue
        when = f"until {i['end']}" if i["start"] <= hm else f"at {i['start']}"
        work = [w for w in day.get("work_list", []) if w["task_id"] in open_tasks]
        if i["kind"] == "fixed" and i["area"] == "work" and work:
            for w in work:
                add(f"t:{w['task_id']}", w["title"], "work", f"{i['title']} {when}")
            continue
        title = (nudges.open_titles(i, tasks) or [i["title"]])[0]
        add(f"b:{nudges.key(iso, i)}", title, i["area"], when if title == i["title"] else f"{i['title']} {when}")
    marked = {i.get("task_id") for i in day["items"] if i.get("status") in ("done", "skipped")}
    for t in sorted(open_tasks.values(), key=life._task_sort_key):
        if t["id"] not in marked and (t.get("day") or "") <= iso and not any(d in open_tasks for d in t.get("depends_on", [])):
            add(f"t:{t['id']}", t["title"], t.get("category"), "from your list")
    return out


def fmt_stuck(option):
    return f"🆘 Just this: <b>{esc(option['title'])}</b>\n<i>{esc(option['where'])}</i>\n\n👣 {esc(option['step'])} <i>2 min.</i>"


def stuck_keyboard(ref):
    return InlineKeyboardMarkup([[InlineKeyboardButton("▶️ Start", callback_data=f"st:go:{ref}"),
                                  InlineKeyboardButton("🔀 Something else", callback_data=f"st:alt:{ref}")]])


async def cmd_stuck(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    options = stuck_options(user_id)
    if not options:
        await update.message.reply_text(f"🆘 Nothing left today. You're free.\n\n👣 {nudges.REST_STEP}")
        return
    await update.message.reply_text(fmt_stuck(options[0]), parse_mode="HTML",
                                    reply_markup=stuck_keyboard(options[0]["ref"]))


async def stuck_callback(query, user_id, data):
    _, act, ref = data.split(":", 2)
    options = stuck_options(user_id)
    n = next((n for n, o in enumerate(options) if o["ref"] == ref), None)
    if act == "go" and n is not None:
        if ref.startswith("b:"):    # two minutes on something hours away must not cost its reminder
            _, item = nudges.find(load_days(user_id), ref[2:])
            soon = now_local() + timedelta(minutes=nudges.lead(load_life(user_id)))
            if nudges.at(ref[2:12], item["start"]) <= soon:
                start_block(user_id, ref[2:])
        o = options[n]
        await edit_quietly(query, f"▶️ <b>{esc(o['title'])}</b> — go!\n👣 {esc(o['step'])}\n"
                                  "After 2 minutes you can stop. Or keep going.")
    elif not options:
        await edit_quietly(query, f"Nothing left today. You're free.\n👣 {nudges.REST_STEP}")
    elif n is not None and len(options) == 1:
        await edit_quietly(query, fmt_stuck(options[0]) + "\n\nThat's the only thing left today.", InlineKeyboardMarkup(
            [stuck_keyboard(ref).inline_keyboard[0][:1]]))
    else:       # the next one; or the best one if the plan changed under an old button
        o = options[0 if n is None else (n + 1) % len(options)]
        await edit_quietly(query, fmt_stuck(o), stuck_keyboard(o["ref"]))


KB_ACTIONS = {KB_NOW: cmd_now, KB_TODAY: cmd_today, KB_ADD: press_add, KB_STUCK: cmd_stuck}


# ── weekly review ────────────────────────────────────────────────────────────

def review_week_start(today):
    """Monday of the week being reviewed: this week, or last week if it's Monday morning-ish."""
    monday = today - timedelta(days=today.weekday())
    return monday - timedelta(days=7) if today.weekday() == 0 else monday


def build_review_items(user_id, monday):
    lf    = load_life(user_id)
    stats = life.week_stats({"days": week_days(user_id, monday)})
    items = []
    for k, a in lf["areas"].items():
        s = stats.get(k, {})
        items.append({"key": k, "label": f"{a['emoji']} {a['label']}",
                      "stat": f"{s.get('done', 0)}/{s.get('planned', 0)}"})
    for f in lf["fixed"]:
        if f["area"] != "work":
            s = stats.get(f["name"], {})
            items.append({"key": f["name"], "label": f"🔁 {f['name']}",
                          "stat": f"{s.get('done', 0)}/{s.get('planned', 0)}"})
    items.append({"key": "work", "label": "💼 Work tasks", "stat": ""})
    return items, stats


def review_keyboard_v2(items, ratings):
    rows = []
    for n, it in enumerate(items):
        mark = RATING_MARK.get(ratings.get(it["key"]), "")
        label = f"{mark} {it['label']} {it['stat']}".strip()
        rows.append([
            InlineKeyboardButton(label[:28], callback_data="noop"),
            InlineKeyboardButton("✅", callback_data=f"rw:{n}:worked"),
            InlineKeyboardButton("🌓", callback_data=f"rw:{n}:partly"),
            InlineKeyboardButton("❌", callback_data=f"rw:{n}:didnt"),
        ])
    rows.append([InlineKeyboardButton("Next →", callback_data="rw_done")])
    return InlineKeyboardMarkup(rows)


async def start_review(bot, user_id, user_data):
    monday = review_week_start(now_local().date())
    items, _ = build_review_items(user_id, monday)
    user_data["review2"] = {"week": monday.isoformat(), "items": items, "ratings": {}}
    await bot.send_message(
        chat_id=user_id,
        text=("🧭 <b>Weekly review</b> — week of " + monday.strftime("%-d %b") + "\n\n"
              "For each one: did it work for you this week? (numbers = blocks done/planned)\n"
              "Skip any you don't care about, then tap <b>Next</b>."),
        parse_mode="HTML",
        reply_markup=review_keyboard_v2(items, {}),
    )


async def cmd_review(update: Update, context: ContextTypes.DEFAULT_TYPE):
    register_user(update.effective_user.id)
    await start_review(context.bot, update.effective_user.id, context.user_data)


async def review_job(context: ContextTypes.DEFAULT_TYPE):
    user_id = context.job.data
    use_tz(user_id)
    try:
        await start_review(context.bot, user_id, context.application.user_data[user_id])
    except Exception:
        logger.exception("Review prompt failed for %s", user_id)


async def finish_review(message, user_id, user_data, reflection):
    rv = user_data.pop("review2", None)
    user_data.pop("awaiting", None)
    if not rv:
        await message.reply_text("That review has expired — send /review to start again.")
        return
    status = await message.reply_text("🧠 Thinking about your week…")
    monday = date.fromisoformat(rv["week"])
    lf     = load_life(user_id)
    labels = {it["key"]: it["label"] for it in rv["items"]}
    tasks  = load_tasks(user_id)
    week_ids = {w["task_id"] for d in week_days(user_id, monday) for w in d.get("work_list", [])}
    past = load_reviews(user_id)[-4:]
    payload = {
        "week_of": rv["week"],
        "plan_stats": life.week_stats({"days": week_days(user_id, monday)}),
        "my_ratings": {labels.get(k, k): v for k, v in rv["ratings"].items()},
        "my_reflection": reflection or "",
        "my_journal_this_week": journal.for_claude([e for e in journal.between(load_journal(user_id), monday, monday + timedelta(days=6))
                                                    if not journal.is_crisis(e["text"])], limit=20),
        "work_tasks_planned_this_week": [{"title": t["title"], "done": bool(t.get("done"))}
                                         for t in tasks if t["id"] in week_ids],
        "open_tasks": len([t for t in tasks if not t.get("done")]),
        "past_reviews": [{"week_of": r["week"], "ratings": r.get("ratings"),
                          "summary": (r.get("result") or {}).get("summary")} for r in past],
        "settings": {"areas": lf["areas"], "fixed": lf["fixed"],
                     "day_start": lf["day_start"], "day_end": lf["day_end"]},
    }
    allowed = ai_allowed(user_id)
    result = await coach.weekly_review(payload) if allowed else None
    reviews = load_reviews(user_id)
    reviews.append({"week": rv["week"], "ratings": payload["my_ratings"], "reflection": reflection,
                    "stats": payload["plan_stats"], "result": result, "applied": []})
    save_reviews(user_id, reviews)

    if not result:
        await status.edit_text("Saved your review. " + (AI_DENIED if not allowed else
                               "I couldn't reach Claude for suggestions right now — try /review again later."),
                               reply_markup=InlineKeyboardMarkup(
                                   [[InlineKeyboardButton("📅 Plan next week", callback_data="plan_next")]]))
        return
    lines = [f"🧭 <b>Your week</b>\n{esc(result['summary'])}"]
    if result.get("wins"):
        lines.append("🏆 <b>Wins</b>\n" + "\n".join(f"• {esc(w)}" for w in result["wins"]))
    sugg = result.get("suggestions", [])
    if sugg:
        lines.append("💡 <b>Suggestions</b>\n" + "\n".join(f"{n}. {esc(s['text'])}" for n, s in enumerate(sugg, 1)))
    rows = [[InlineKeyboardButton(f"Apply #{n}: {describe_change(s['change'], lf)}"[:60], callback_data=f"ap:{n}")]
            for n, s in enumerate(sugg, 1) if s["change"]["type"] != "none" and s["change"]["area"] in lf["areas"]]
    rows.append([InlineKeyboardButton("📅 Plan next week", callback_data="plan_next")])
    await status.edit_text("\n\n".join(lines), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(rows))


def describe_change(ch, lf):
    a = lf["areas"].get(ch["area"], {})
    name = a.get("label", ch["area"])
    if ch["type"] == "area_hours":
        return f"{name} → {ch['number']:g}h/week"
    if ch["type"] == "area_block":
        return f"{name} → {int(ch['number'])} min blocks"
    if ch["type"] == "area_when":
        return f"{name} → {ch['when']}"
    return ""


async def apply_suggestion(query, user_id, n):
    reviews = load_reviews(user_id)
    if not reviews or not reviews[-1].get("result"):
        await query.answer("Nothing to apply.", show_alert=True)
        return
    rec = reviews[-1]
    if n in rec["applied"]:
        await query.answer("Already applied.")
        return
    ch = rec["result"]["suggestions"][n - 1]["change"]
    field = {"area_hours": "hours", "area_block": "block", "area_when": "when"}[ch["type"]]
    value = ch["when"] if field == "when" else ch["number"]
    lf = load_life(user_id)
    try:
        msg = apply_area_change(lf, ch["area"], field, value)
    except ValueError as e:
        await query.answer(str(e), show_alert=True)
        return
    save_life(user_id, lf)
    rec["applied"].append(n)
    save_reviews(user_id, reviews)
    await query.answer(f"Applied: {msg}"[:190], show_alert=True)


async def cmd_coach(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    question = " ".join(context.args)[:MAX_QUESTION_CHARS]
    if not question:
        await update.message.reply_text(
            "Ask me anything about your plan, habits or routines, e.g.\n"
            "/coach I keep skipping exercise, what should I change?")
        return
    await coach_answer(update.message, user_id, question)


async def coach_answer(message, user_id, question):
    if not ai_allowed(user_id):
        await message.reply_text(AI_DENIED)
        return
    status = await message.reply_text("🧠 …")
    now = now_local()
    lf = load_life(user_id)
    ctx = {
        "now": now.strftime("%A %Y-%m-%d %H:%M"),
        "today": get_day(user_id, now.date()),
        "last_7_days": recent_stats(user_id),
        "settings": {"areas": lf["areas"], "fixed": lf["fixed"], "day_start": lf["day_start"], "day_end": lf["day_end"]},
        "open_tasks": [t["title"] for t in load_tasks(user_id) if not t.get("done")][:30],
        "latest_review": (load_reviews(user_id) or [None])[-1],
    }
    answer = await coach.ask(question, ctx)
    await status.edit_text(answer or "I couldn't reach Claude right now — try again in a bit.")


# ─── ADHD JOURNAL ─────────────────────────────────────────────────────────────

def load_journal(user_id):
    path = _path(user_id, "journal")
    return json.load(open(path)) if os.path.exists(path) else []


def save_journal(user_id, entries):
    _atomic_write(_path(user_id, "journal"), entries, indent=1, ensure_ascii=False)


def load_journal_weeks(user_id):
    path = _path(user_id, "journal_weeks")
    return json.load(open(path)) if os.path.exists(path) else []


def journal_keyboard(entry):
    rows = []
    if entry["next_step"] and not entry.get("task_id"):
        rows.append([InlineKeyboardButton("➕ Add that step to today", callback_data=f"jr:add:{entry['id']}")])
    rows.append([InlineKeyboardButton("🗑 Delete entry", callback_data=f"jr:del:{entry['id']}")])
    return InlineKeyboardMarkup(rows)


def fmt_journal_reply(entry):
    text = "📔 " + (esc(entry["reply"]) if entry["reply"] else "Saved to your journal.")
    if entry["next_step"]:
        mins = f" ({fmt_duration(entry['minutes'])})" if entry["minutes"] else ""
        text += f"\n\n👣 <b>{esc(entry['next_step'])}</b>{mins}"
    return text


async def journal_entry(message, user_id, text):
    """Save what was said first, then answer it. The entry is kept even if Claude can't be reached."""
    now = now_local()
    entries = load_journal(user_id)
    entry = journal.new_entry(entries, text, now)
    save_journal(user_id, entries + [entry])
    if journal.is_crisis(text):
        await message.reply_text(journal.CRISIS_TEXT, parse_mode="HTML", reply_markup=journal_keyboard(entry))
        return
    if not ai_allowed(user_id, "journal"):
        await message.reply_text(fmt_journal_reply(entry), parse_mode="HTML", reply_markup=journal_keyboard(entry))
        return
    status = await message.reply_text("📔 …")
    day = get_day(user_id, now.date()) or {"items": []}
    ctx = {
        "now": now.strftime("%A %Y-%m-%d %H:%M"),
        "recent_entries": journal.for_claude(journal.last_days(entries, now.date(), 14), limit=10),
        "today": [{"time": f"{i['start']}-{i['end']}", "what": i["title"], "status": i.get("status")} for i in day["items"]],
        "open_tasks": [t["title"] for t in load_tasks(user_id) if not t.get("done")][:15],
    }
    ai = await coach.journal_reply(entry["text"], ctx)
    if ai:
        entries = load_journal(user_id)      # it may have changed while Claude was thinking
        full = journal.new_entry([], text, now, ai) | {"id": entry["id"]}
        entries = [full if e["id"] == entry["id"] else e for e in entries]
        save_journal(user_id, entries)
        entry = full
    await status.edit_text(fmt_journal_reply(entry), parse_mode="HTML", reply_markup=journal_keyboard(entry))


def fmt_journal_log(entries, n=7):
    if not entries:
        return "📔 Your journal is empty. Send /journal, then talk."
    lines = [f"📔 <b>Last {min(n, len(entries))} of {len(entries)} entries</b>"]
    for e in entries[-n:]:
        when = datetime.fromisoformat(e["at"]).strftime("%a %-d %b, %H:%M")
        said = e["text"] if len(e["text"]) <= 220 else e["text"][:220].rstrip() + "…"
        tags = " · ".join(journal.STRUGGLES[s] for s in e["struggles"])
        lines.append(f"<b>{e['id']}.</b> {when}\n{esc(said)}" + (f"\n<i>{esc(tags)}</i>" if tags else ""))
    return "\n\n".join(lines) + "\n\n<code>/journal delete 3</code> removes entry 3."


async def journal_week_text(user_id):
    """This week's patterns and advice for the week ahead. None if there is nothing to say."""
    today = now_local().date()
    week = journal.last_days(load_journal(user_id), today)
    if not week:
        return None
    st = journal.stats(week)
    avg = " · ".join(f"{k} {st[k]}/5" for k in ("mood", "energy", "focus") if st[k])
    head = f"📔 <b>Your journal week</b>\n{st['entries']} {'entry' if st['entries'] == 1 else 'entries'} on {st['days']} {'day' if st['days'] == 1 else 'days'}" + (f"\nAverage {avg}" if avg else "")
    if st["struggles"]:
        head += "\nMost often: " + ", ".join(f"{journal.STRUGGLES[s]} ({c})" for s, c in st["struggles"][:3])
    parts = [head]
    # crisis entries are answered with people to call, not analysed
    for_ai = [e for e in week if not journal.is_crisis(e["text"])]
    result = None
    if for_ai and ai_allowed(user_id):
        soon = (today + timedelta(days=8)).isoformat()
        past = load_journal_weeks(user_id)
        result = await coach.journal_week({
            "today": today.strftime("%A %Y-%m-%d"), "stats": st, "entries": journal.for_claude(for_ai),
            "plan_last_7_days": recent_stats(user_id),
            "due_soon": [{"title": t["title"], "deadline": t["deadline"]} for t in load_tasks(user_id)
                         if not t.get("done") and t.get("deadline") and t["deadline"] <= soon][:15],
            "last_recommendations": past[-1]["result"]["next_week"] if past else [],
        })
        if not load_journal(user_id):       # deleted while Claude was thinking: don't write it back
            return None
        if result:
            _atomic_write(_path(user_id, "journal_weeks"), (past + [{"on": today.isoformat(), "result": result}])[-26:],
                          indent=1, ensure_ascii=False)
    if result:
        for title, key in (("🔎 <b>What I noticed</b>", "noticed"), ("🌱 <b>What helped</b>", "worked"),
                           ("🧭 <b>For the week ahead</b>", "next_week")):
            if result.get(key):
                parts.append(title + "\n" + "\n".join(f"• {esc(x)}" for x in result[key]))
        if result.get("watch_for"):
            parts.append("⚠️ <b>Watch for</b>\n" + esc(result["watch_for"]))
    elif for_ai:
        parts.append("I couldn't get recommendations from Claude this time. Try <code>/journal week</code> later.")
    if any(journal.is_crisis(e["text"]) for e in week):
        parts.append("💛 You had a very hard moment this week. Samaritans are there any time on <b>116 123</b>.")
    return "\n\n".join(parts)


async def run_journal(message, user_id, user_data, cmd):
    if cmd == "log":
        await reply_long(message.reply_text, fmt_journal_log(load_journal(user_id)))
    elif cmd == "week":
        status = await message.reply_text("📔 Reading your week…")
        text = await journal_week_text(user_id)
        await status.delete()
        await reply_long(message.reply_text, text or "📔 No journal entries in the last 7 days. Send /journal, then talk.")
    else:
        user_data["journal_until"] = now_local() + timedelta(minutes=journal.MODE_MINUTES)
        await message.reply_text("📔 I'm listening. Send a voice note or type: what's going on, and how does it feel?")


async def cmd_journal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    register_user(user_id)
    msg, args = update.message, context.args
    context.user_data.pop("journal_until", None)
    if not args:
        await run_journal(msg, user_id, context.user_data, "write")
    elif len(args) == 1 and args[0].lower() in ("log", "week"):
        await run_journal(msg, user_id, context.user_data, args[0].lower())
    elif len(args) == 2 and args[0].lower() == "delete" and args[1].isdigit():
        entries = load_journal(user_id)
        keep = [e for e in entries if e["id"] != int(args[1])]
        save_journal(user_id, keep)
        await msg.reply_text("🗑 Deleted." if len(keep) < len(entries) else "There's no entry with that number. See /journal log.")
    else:
        await journal_entry(msg, user_id, " ".join(args))


async def journal_callback(query, user_id, data):
    _, act, eid = data.split(":")
    entries = load_journal(user_id)
    entry = next((e for e in entries if e["id"] == int(eid)), None)
    if not entry:
        await query.edit_message_reply_markup(reply_markup=None)
        return
    if act == "del":
        save_journal(user_id, [e for e in entries if e["id"] != entry["id"]])
        await query.edit_message_text("🗑 Entry deleted.")
    elif act == "add" and entry["next_step"] and not entry.get("task_id"):
        fields = {"when": {"day": now_local().date().isoformat()}}
        if entry["minutes"]:
            fields["minutes"] = entry["minutes"]
        entry["task_id"], _ = _create_task(user_id, entry["next_step"], fields)
        save_journal(user_id, entries)
        make_plan(user_id)
        await query.edit_message_text(fmt_journal_reply(entry) + "\n\n✅ Added to today.", parse_mode="HTML",
                                      reply_markup=journal_keyboard(entry))


async def weekly_plan_job(context: ContextTypes.DEFAULT_TYPE):
    """Runs every hour: where it is now Sunday evening, plan next week and send it."""
    for user_id in get_all_users():
        if user_id not in get_all_users():     # deleted their data since this job started
            continue
        try:
            use_tz(user_id)
            now = now_local()
            if (now.weekday(), now.hour) != (6, DEFAULT_CONFIG["sunday_notify_hour"]):
                continue
            plan = make_plan(user_id, life.next_monday(now_local().date()))
            await context.bot.send_message(chat_id=user_id, text="🗓️ <b>Sunday check-in!</b> Here's next week:",
                                           parse_mode="HTML")
            await reply_long(lambda *a, **kw: context.bot.send_message(user_id, *a, **kw),
                             format_plan(user_id, plan))
            if text := await journal_week_text(user_id):
                await reply_long(lambda *a, **kw: context.bot.send_message(user_id, *a, **kw), text)
        except Exception as e:
            logger.warning(f"Failed to send weekly plan to {user_id}: {e}")


# ─── MY DATA ──────────────────────────────────────────────────────────────────

def mydata_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📥 Download a copy", callback_data="md:get")],
        [InlineKeyboardButton("🗑 Delete everything", callback_data="md:ask")],
    ])


def mydata_text(user_id):
    stored = mydata.summary(mydata.collect(DATA_DIR, user_id))
    if user_id in get_all_users():
        stored.append("your Telegram ID")
    if not stored:
        return None
    ai = ("<b>Claude is on for your account.</b> To answer you, the bot sends Claude what you write or say, with "
          "related tasks, plans, reviews and journal entries."
          if user_id in AI_USERS else
          "<b>Claude is off for your account.</b> Nothing you write is sent to it.")
    return ("🔐 <b>Your data</b>\n\n<b>Stored on the computer running this bot:</b>\n"
            + "\n".join(f"• {line}" for line in stored)
            + "\n\nVoice notes are turned into text there, then the audio is deleted.\n\n" + ai)


async def cmd_mydata(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = mydata_text(update.effective_user.id)
    await update.message.reply_text(text or MYDATA_NONE, parse_mode="HTML",
                                    reply_markup=mydata_keyboard() if text else None)


MYDATA_NONE = "🔐 I have nothing stored about you. Send /start to set up a planner."


def erase_user(user_id, context):
    """Forget this person: files, registration, scheduled messages and anything half-finished."""
    unregister_user(user_id)
    mydata.erase(DATA_DIR, user_id)
    schedule_user_jobs(context.job_queue, user_id)     # no settings left, so this only cancels
    context.user_data.clear()
    _voice_times.pop(user_id, None)
    # _ai_usage stays until restart: deleting must not reset today's Claude limit


async def mydata_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query   = update.callback_query
    user_id = query.from_user.id
    act     = query.data.split(":")[1]
    await query.answer()
    if act == "get":
        data = mydata.collect(DATA_DIR, user_id)
        if not data and user_id not in get_all_users():
            await query.edit_message_text(MYDATA_NONE)
            return
        now = now_local()
        # to the person, not the chat: the button may have been tapped in a group
        await context.bot.send_document(
            chat_id=user_id, document=mydata.export_bytes(data, user_id, now.isoformat(timespec="seconds")),
            filename=f"planner-data-{now.date().isoformat()}.json",
            caption="📥 Everything the planner has stored about you. It opens in any text editor.")
    elif act == "ask":
        await query.edit_message_text(
            "🗑 <b>Delete everything?</b>\n\nYour tasks, plans, reviews, journal and settings will be gone, and "
            "check-ins will stop. <b>This can't be undone.</b>\n\n"
            "It doesn't remove the messages in this chat, text already sent to Claude, or backups made by "
            "whoever runs this bot.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("Keep my data", callback_data="md:keep")],
                [InlineKeyboardButton("📥 Download a copy first", callback_data="md:get")],
                [InlineKeyboardButton("🗑 Yes, delete everything", callback_data="md:erase")],
            ]))
    elif act == "erase":
        erase_user(user_id, context)
        await query.edit_message_text("🗑 Done. Your data is deleted and check-ins are off.\n\n"
                                      "Send /start if you ever want a fresh planner.")
    else:
        await query.edit_message_text("👍 Nothing was deleted.")


# ─── FAQ ──────────────────────────────────────────────────────────────────────

def faq_menu():
    return InlineKeyboardMarkup(faq.menu_rows(InlineKeyboardButton))


def faq_back():
    return InlineKeyboardMarkup([[InlineKeyboardButton("◀ All topics", callback_data="faq_menu")]])


async def cmd_faq(update: Update, context: ContextTypes.DEFAULT_TYPE):
    key = faq.find(context.args[0]) if context.args else None
    if key:
        await update.message.reply_text(faq.page(key), parse_mode="HTML", reply_markup=faq_back())
    else:
        await update.message.reply_text(faq.INTRO, parse_mode="HTML", reply_markup=faq_menu())


# ─── ERROR HANDLER ────────────────────────────────────────────────────────────

async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.error("Exception while handling update:", exc_info=context.error)
    if isinstance(update, Update) and update.effective_message:
        await update.effective_message.reply_text(
            "⚠️ Something went wrong. Please try again or use /start to reset."
        )


# ─── SUNDAY AUTO-NOTIFY ───────────────────────────────────────────────────────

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

    app.add_handler(TypeHandler(Update, use_sender_tz), group=-2)   # first, and alone: one handler runs per group
    app.add_handler(CommandHandler("start",    cmd_start))
    app.add_handler(CommandHandler("setup",    cmd_setup))
    app.add_handler(CommandHandler("set",      cmd_set))
    app.add_handler(CommandHandler("timezone", cmd_timezone))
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
    app.add_handler(CommandHandler("faq",       cmd_faq))
    app.add_handler(CommandHandler("help",      cmd_faq))
    app.add_handler(CommandHandler("plan",      cmd_plan))
    app.add_handler(CommandHandler("today",     cmd_today))
    app.add_handler(CommandHandler("now",       cmd_now))
    app.add_handler(CommandHandler("areas",     cmd_areas))
    app.add_handler(CommandHandler("area",      cmd_area))
    app.add_handler(CommandHandler("fixed",     cmd_fixed))
    app.add_handler(CommandHandler("briefs",    cmd_briefs))
    app.add_handler(CommandHandler("nudges",    cmd_nudges))
    app.add_handler(CommandHandler("review",    cmd_review))
    app.add_handler(CommandHandler("coach",     cmd_coach))
    app.add_handler(CommandHandler("journal",   cmd_journal))
    app.add_handler(CommandHandler("mydata",    cmd_mydata))
    app.add_handler(CallbackQueryHandler(mydata_callback, pattern=r"^md:"))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, handle_voice))
    app.add_handler(MessageHandler(filters.COMMAND, end_add), group=-1)
    app.add_handler(TypeHandler(Update, offer_keyboard), group=1)
    app.add_error_handler(error_handler)

    app.job_queue.run_custom(
        weekly_plan_job,
        job_kwargs={"trigger": "cron", "minute": 0, "misfire_grace_time": 600},
        name="weekly_plan",
    )
    app.job_queue.run_repeating(nudge_tick, interval=NUDGE_EVERY, first=5, name="nudges",
                                job_kwargs={"coalesce": True, "misfire_grace_time": NUDGE_EVERY})

    async def post_init(app):
        for uid in get_all_users():
            schedule_user_jobs(app.job_queue, uid)
        await app.bot.set_my_commands([
            ("faq",      "❓ How everything works: add, change, remove"),
            ("today",    "Today's plan — tap to tick things off"),
            ("now",      "What should I do right now?"),
            ("journal",  "Talk through how it's going; get help resetting"),
            ("plan",     "Plan the week (add 'next' for next week)"),
            ("list",     "View all your tasks"),
            ("review",   "Weekly review + Claude's suggestions"),
            ("coach",    "Ask Claude about habits, routines, schedule"),
            ("areas",    "Life areas and weekly targets"),
            ("fixed",    "Fixed blocks: work hours, routines"),
            ("briefs",   "Morning/afternoon/evening briefs"),
            ("nudges",   "Reminder just before each block: on, off, minutes"),
            ("setup",    "View all your settings"),
            ("mydata",   "See, download or delete your data"),
            ("set",      "Change day start/end, buffer"),
            ("timezone", "Set where you are, so times are right"),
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
