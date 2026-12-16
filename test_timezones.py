"""Per-user time zones: finding a zone, setup, and that plans and check-ins use each person's clock."""

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from zoneinfo import ZoneInfo

import pytest
from telegram import Update
from telegram.request import BaseRequest

import bot
import timezones

HOME, AWAY = 1, 2      # HOME never picked a zone


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(bot, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(bot, "TZ", ZoneInfo("Europe/London"))
    monkeypatch.setattr(bot, "AI_USERS", set())

    def at(utc):
        fixed = datetime.fromisoformat(utc).replace(tzinfo=timezone.utc)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed.astimezone(tz) if tz else fixed.replace(tzinfo=None)
        monkeypatch.setattr(bot, "datetime", Clock)
    at("2026-12-14T12:00")      # a Monday
    for uid in (HOME, AWAY):
        bot.register_user(uid)
    token = bot._user_tz.set(None)
    yield NS(at=at)
    bot._user_tz.reset(token)


# ── finding a zone ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("said, zone", [
    ("New York", "America/New_York"), ("new york, USA", "America/New_York"), ("  LAGOS ", "Africa/Lagos"),
    ("São Paulo", "America/Sao_Paulo"), ("Europe/Paris", "Europe/Paris"), ("europe/paris", "Europe/Paris"),
    ("Seattle", "America/Los_Angeles"), ("Mumbai", "Asia/Kolkata"), ("UK", "Europe/London"),
    ("Japan", "Asia/Tokyo"), ("Turkey", "Europe/Istanbul"), ("Egypt", "Africa/Cairo"), ("EST", "America/New_York"), ("GMT", "Europe/London"), ("Port-au-Prince", "America/Port-au-Prince"),
])
def test_find(said, zone):
    assert timezones.find(said) == zone


@pytest.mark.parametrize("said", ["", "  ", "buy milk", "5", "../../etc/passwd", "Etc/GMT+5", "Factory", "CST", "/", "a" * 5000])
def test_find_says_no_rather_than_guess(said):
    assert timezones.find(said) is None


def test_every_button_and_nickname_is_a_real_zone():
    for zone in [z for _, z in timezones.COMMON] + list(timezones.NICKNAMES.values()):
        ZoneInfo(zone)


# ── storage ──────────────────────────────────────────────────────────────────

def test_default_is_the_servers_zone_and_bad_values_fall_back(env):
    assert str(bot.user_tz(HOME)) == "Europe/London"
    bot.save_config(AWAY, {"tz": "Mars/Base"})
    assert str(bot.user_tz(AWAY)) == "Europe/London"


def test_now_local_follows_the_user(env):
    bot.save_config(AWAY, {"tz": "Pacific/Auckland"})
    bot.use_tz(AWAY)
    assert bot.now_local().strftime("%a %H:%M") == "Tue 01:00"
    bot.use_tz(HOME)
    assert bot.now_local().strftime("%a %H:%M") == "Mon 12:00"


# ── jobs ─────────────────────────────────────────────────────────────────────

def test_briefs_are_scheduled_in_the_users_zone(env):
    for uid, tz in ((HOME, None), (AWAY, "America/New_York")):
        cfg = {"life": {"briefs_on": True}}
        bot.save_config(uid, cfg | ({"tz": tz} if tz else {}))
    made = []
    jq = NS(jobs=lambda: [], run_daily=lambda cb, time, **kw: made.append((kw["name"], str(time.tzinfo))))
    bot.schedule_user_jobs(jq, HOME)
    bot.schedule_user_jobs(jq, AWAY)
    assert len(made) == 8
    assert {tz for n, tz in made if n.startswith("u1:")} == {"Europe/London"}
    assert {tz for n, tz in made if n.startswith("u2:")} == {"America/New_York"}


def weekly(env, utc):
    sent = []

    async def send(*a, **kw):
        sent.append((kw.get("chat_id") or a[0], kw.get("text") or a[1]))
    env.at(utc)
    asyncio.run(bot.weekly_plan_job(NS(bot=NS(send_message=send))))
    return sent


def test_weekly_plan_goes_out_at_each_persons_sunday_evening(env):
    bot.save_config(AWAY, {"tz": "Pacific/Auckland"})        # UTC+13 in December
    assert {u for u, _ in weekly(env, "2026-12-20T07:00")} == {AWAY}
    assert bot.load_schedule(AWAY)["start"] == "2026-12-21"   # their next Monday, not the one after
    assert {u for u, _ in weekly(env, "2026-12-20T20:00")} == {HOME}
    assert weekly(env, "2026-12-20T21:00") == []


@pytest.mark.parametrize("zone", ["Asia/Kolkata", "Asia/Kathmandu", "America/New_York", "Europe/London", "Pacific/Kiritimati"])
def test_weekly_plan_arrives_once_a_week_everywhere(env, zone):
    bot.save_config(AWAY, {"tz": zone})
    hits = [h for d in range(19, 23) for h in range(24)
            if any(u == AWAY for u, _ in weekly(env, f"2026-12-{d}T{h:02d}:00"))]
    assert len(hits) == 1


# ── through the real library, with only the network replaced ─────────────────

class FakeTelegram(BaseRequest):
    read_timeout = 1

    def __init__(self):
        self.calls = []

    async def initialize(self):
        pass

    async def shutdown(self):
        pass

    async def do_request(self, url, method, request_data=None, **kw):
        import json
        name, params = url.rsplit("/", 1)[1], dict(request_data.parameters) if request_data else {}
        self.calls.append((name, params))
        result = True
        if name == "getMe":
            result = {"id": 9, "is_bot": True, "first_name": "B", "username": "b"}
        elif name in ("sendMessage", "editMessageText"):
            result = {"message_id": 1, "date": 0, "chat": {"id": AWAY, "type": "private"}, "text": "x"}
        return 200, json.dumps({"ok": True, "result": result}).encode()


@pytest.fixture
def chat(env, monkeypatch):
    """chat("/start", ["tz:…"], …): strings are messages, one-item lists are button taps. Returns what the bot said."""
    net, made, build = FakeTelegram(), {}, bot.Application.builder
    monkeypatch.setattr(bot, "BOT_TOKEN", "1:x")
    monkeypatch.setattr(bot.Application, "builder", lambda: build().request(net).get_updates_request(FakeTelegram()))
    monkeypatch.setattr(bot.Application, "run_polling", lambda self, **kw: made.update(app=self))
    bot.main()
    app = made["app"]

    def run(*steps, user=AWAY):
        who, where = {"id": user, "is_bot": False, "first_name": "A"}, {"id": user, "type": "private"}

        def update(n, step):
            msg = {"message_id": n, "date": 0, "chat": where, "from": who, "text": step if isinstance(step, str) else "x"}
            if isinstance(step, str):
                if step.startswith("/"):
                    msg["entities"] = [{"type": "bot_command", "offset": 0, "length": len(step.split()[0])}]
                return {"update_id": n, "message": msg}
            return {"update_id": n, "callback_query": {"id": "1", "from": who, "chat_instance": "1",
                                                       "data": step[0], "message": msg}}

        async def go():
            async with app:
                for n, step in enumerate(steps, 1):
                    await app.process_update(Update.de_json(update(n, step), app.bot))
        start = len(net.calls)
        asyncio.run(go())
        return [p["text"] for name, p in net.calls[start:] if name in ("sendMessage", "editMessageText")]
    run.app = app
    return run


def test_setup_asks_for_the_zone_and_then_uses_it(chat):
    said = chat("/start", ["ob_day_done"], "9", "17")
    assert "what time is it" in said[-1].lower()
    said = chat(["tz:America/New_York"])
    assert "New York" in said[0] and "07:00" in said[0] and said[-1] == bot.FIRST_STEP_TEXT
    assert bot.load_config(AWAY)["tz"] == "America/New_York"
    assert any(f["area"] == "work" and f["start"] == "09:00" for f in bot.load_life(AWAY)["fixed"])


def test_setup_ends_by_asking_for_the_first_tasks_not_a_command_list(chat):
    said = chat("/start")
    assert "plan your week" in said[0] and "4 quick questions" in said[0]
    said = chat(["ob_day_done"], "9", "17", "Lagos")
    assert said[-1] == bot.FIRST_STEP_TEXT and "/areas" not in said[-1] and "/start" in said[-1]
    chat("buy milk")
    assert [t["title"].lower() for t in bot.load_tasks(AWAY)] == ["buy milk"]


def test_start_after_setup_still_shows_every_command(chat):
    chat("/start", ["ob_day_done"], "9", "17", "Lagos")
    assert chat("/start")[-1] == bot.HELP_TEXT


def test_setup_accepts_a_typed_city_and_asks_again_if_unknown(chat):
    said = chat("/start", ["ob_day_done"], "9", "17", "Nowhereville", "Lagos")
    assert "don't know" in said[-3] and "Lagos" in said[-2]
    assert bot.load_config(AWAY)["tz"] == "Africa/Lagos" and bot.load_tasks(AWAY) == []


def test_start_again_gets_you_out_of_the_zone_question(chat):
    chat("/start", ["ob_day_done"], "9", "17", "/start", "buy milk")
    assert [t["title"].lower() for t in bot.load_tasks(AWAY)] == ["buy milk"]


def test_timezone_command(chat):
    bot.save_config(AWAY, {"work_day_nums": [0], "life": {"briefs_on": True}})
    assert "London" in chat("/timezone")[0]
    assert "don't know" in chat("/timezone Nowhereville")[0]
    assert "Tokyo" in chat("/timezone tokyo")[0]
    cfg = bot.load_config(AWAY)
    assert cfg["tz"] == "Asia/Tokyo" and cfg["life"]["briefs_on"]
    jobs = [j for j in chat.app.job_queue.jobs() if j.name.startswith("u2:") and not j.removed]
    assert len(jobs) == 4 and {str(j.job.trigger.timezone) for j in jobs} == {"Asia/Tokyo"}
    assert "Asia/Tokyo" in chat("/setup")[0]


def test_a_forged_button_cannot_save_a_bad_zone(chat):
    chat(["tz:../../etc/passwd"])
    assert "tz" not in bot.load_config(AWAY)


def test_tomorrow_is_each_persons_tomorrow(chat):
    bot.save_config(AWAY, {"tz": "Pacific/Auckland"})        # already Tuesday there
    bot.save_config(HOME, {})
    chat("call the bank tomorrow at 10")
    chat("call the bank tomorrow at 10", user=HOME)
    assert bot.load_tasks(AWAY)[0]["day"] == "2026-12-16"
    assert bot.load_tasks(HOME)[0]["day"] == "2026-12-15"
    chat("/event wed 10:00 11:00 Dentist", "/event tue 10:00 11:00 Today")
    assert [e["date"] for e in bot.load_events(AWAY)] == ["2026-12-16", "2026-12-15"]


def test_changing_zone_does_not_reset_the_claude_limit(env, monkeypatch):
    monkeypatch.setattr(bot, "AI_USERS", {AWAY})
    monkeypatch.setattr(bot, "AI_DAILY_LIMIT", 1)
    bot._ai_usage.clear()
    assert bot.ai_allowed(AWAY)
    bot.save_config(AWAY, {"tz": "Pacific/Auckland"})
    bot.use_tz(AWAY)
    assert not bot.ai_allowed(AWAY)


def test_nudges_use_each_persons_clock(env, monkeypatch):
    cfg = bot.load_config(AWAY)
    cfg["tz"] = "Asia/Tokyo"
    bot.save_config(AWAY, cfg)
    seen = {}

    async def record(_bot, user_id):
        seen[user_id] = bot.now_local().strftime("%H:%M")
    monkeypatch.setattr(bot, "send_nudges", record)
    asyncio.run(bot.nudge_tick(NS(bot=None)))
    assert seen == {HOME: "12:00", AWAY: "21:00"}
