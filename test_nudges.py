"""Block nudges, the reply keyboard and "I'm stuck", with a fake Telegram and a frozen clock."""

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from zoneinfo import ZoneInfo

import pytest
from telegram import ReplyKeyboardMarkup, Update
from telegram.error import BadRequest, Forbidden, NetworkError, TimedOut
from telegram.request import BaseRequest

import bot
import faq
import life
import nudges

UID = 42
TODAY = "2026-12-14"   # a Monday


def block(start, end, title, kind="area", area="side", **kw):
    return {"id": kw.pop("id", "0"), "kind": kind, "area": area, "title": title,
            "start": start, "end": end, "status": None, **kw}


class Env:
    """One user, a clock you can set, and everything the bot sent."""

    def __init__(self, monkeypatch):
        self.mp, self.sent, self.edits, self.ud, self.fail = monkeypatch, [], [], {}, None
        self.at("08:00")

        async def send(chat_id=None, text=None, **kw):
            if self.fail:
                raise self.fail
            self.sent.append(NS(chat=chat_id, text=text, kb=kw.get("reply_markup")))
            return NS(message_id=len(self.sent))

        async def nothing(*a, **kw):
            pass

        async def reply(text, **kw):
            return await send(UID, text, **kw)
        self.bot = NS(send_message=send, edit_message_reply_markup=nothing)
        self.ctx = NS(user_data=self.ud, args=[], bot=self.bot, application=NS(job_queue=None))
        self.msg = NS(reply_text=reply, text=None)
        self.upd = NS(effective_user=NS(id=UID), effective_chat=NS(type="private"), message=self.msg,
                      callback_query=None)

    def at(self, hm, day=TODAY):
        self.mp.setattr(bot, "now_local", lambda: datetime.fromisoformat(f"{day}T{hm}"))

    def day(self, *items, work_list=(), iso=TODAY):
        store = bot.load_days(UID)
        store[iso] = {"date": iso, "items": [dict(i, id=str(n)) for n, i in enumerate(items)],
                      "work_list": list(work_list)}
        bot.save_days(UID, store)

    def items(self, iso=TODAY):
        return bot.load_days(UID)[iso]["items"]

    def setting(self, **kw):
        bot.save_life(UID, {**bot.load_life(UID), **kw})

    def tick(self, hm=None):
        if hm:
            self.at(hm)
        before = len(self.sent)
        asyncio.run(bot.nudge_tick(self.ctx))
        return self.sent[before:]

    def press(self, text):
        self.msg.text = text
        before = len(self.sent)
        asyncio.run(bot.handle_text(self.upd, self.ctx))
        return self.sent[before:]

    def tap(self, data):
        async def edit(text=None, **kw):
            self.edits.append(NS(text=text, kb=kw.get("reply_markup")))

        async def nothing(*a, **kw):
            pass
        q = NS(data=data, from_user=NS(id=UID), answer=nothing, message=NS(text="q", text_html="q"),
               edit_message_text=edit, edit_message_reply_markup=edit)
        asyncio.run(bot.handle_callback(NS(callback_query=q), self.ctx))
        return self.edits[-1]


def buttons(kb):
    return {b.text: b.callback_data for row in kb.inline_keyboard for b in row}


def button(kb, word):
    return next(d for t, d in buttons(kb).items() if word in t)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(bot, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(bot, "AI_USERS", {UID})

    async def no_claude(*a, **kw):
        raise AssertionError("Claude was called")
    for name in ("brief_note", "ask", "journal_reply", "parse_request"):
        monkeypatch.setattr(bot.coach, name, no_claude)
    e = Env(monkeypatch)
    bot.register_user(UID)
    e.setting(briefs_on=True)
    return e


def ship_task(env):
    bot.save_tasks(UID, bot.load_tasks(UID) + [{"id": 90, "title": "Ship landing page", "done": False, "category": "side"}])


SIDE = block("18:00", "19:30", "Side project", tasks=["Ship landing page"])


# ── when nudges are sent ─────────────────────────────────────────────────────

def test_nudge_five_minutes_before_once(env):
    ship_task(env)
    env.day(SIDE)
    assert env.tick("17:54") == []
    [n] = env.tick("17:55")
    assert n.chat == UID and "Side project" in n.text and "18:00" in n.text and "Ship landing page" in n.text
    assert [t.split()[-1] for t in buttons(n.kb)] == ["Start", "min", "Skip"]
    assert env.tick("17:55") == [] and env.tick("17:58") == []


def test_restart_neither_repeats_nor_loses_nudges(env):
    """All state is on disk: nothing in memory is needed for the next tick."""
    env.day(SIDE, block("20:00", "21:00", "Down time", area="downtime"))
    [n] = env.tick("17:55")
    env.tap(button(n.kb, "Snooze"))
    env.ctx = NS(user_data={}, args=[], bot=env.bot, application=NS(job_queue=None))
    assert env.tick("17:56") == []
    assert len(env.tick("18:05")) == 1
    assert len(env.tick("19:55")) == 1


def test_no_late_nudge_for_a_block_that_already_began(env):
    env.day(SIDE)
    assert env.tick("18:00") == [] and env.tick("18:20") == []


def test_down_for_a_moment_still_nudges_before_the_start(env):
    env.day(SIDE)
    assert len(env.tick("17:59")) == 1


def test_block_just_after_midnight_is_nudged_the_evening_before(env):
    env.day(iso=TODAY)
    env.day(block("00:02", "00:30", "Taxi", "event", "event"), iso="2026-12-15")
    bot.save_events(UID, [{"id": 1, "title": "Taxi", "date": "2026-12-15", "start": "00:02", "end": "00:30"}])
    assert len(env.tick("23:57")) == 1


@pytest.mark.parametrize("status", ["done", "partial", "skipped"])
def test_no_nudge_for_marked_blocks(env, status):
    env.day({**SIDE, "status": status})
    assert env.tick("17:55") == []


def test_work_block_gets_one_nudge_and_its_list_gets_none(env):
    bot.save_tasks(UID, [{"id": 1, "title": "Budget", "done": False}, {"id": 2, "title": "Slides", "done": False}])
    env.day(block("08:30", "16:30", "Work", "fixed", "work"), work_list=[
        {"task_id": 1, "title": "Budget", "minutes": 60, "priority": "high"},
        {"task_id": 2, "title": "Slides", "minutes": 60, "priority": "low"}])
    assert len(env.tick("08:25")) == 1
    assert [env.tick(f"{h:02d}:{m:02d}") for h in range(9, 16) for m in (0, 25, 55)] == [[]] * 21


def test_tasks_finished_or_deleted_elsewhere_are_not_nudged(env):
    env.day(block("18:00", "18:30", "Buy milk", "task", "personal", task_id=1),
            block("18:00", "18:30", "Ring Sam", "task", "personal", task_id=2),
            block("18:00", "18:30", "Moved", "task", "personal", task_id=3),
            block("18:00", "18:30", "Real", "task", "personal", task_id=4))
    bot.save_tasks(UID, [{"id": 1, "title": "Buy milk", "done": True},
                         {"id": 3, "title": "Moved", "done": False, "day": "2026-12-18"},
                         {"id": 4, "title": "Real", "done": False}])
    [n] = env.tick("17:56")
    assert "Real" in n.text


def test_removed_events_routines_and_areas_are_not_nudged(env):
    env.day(block("18:00", "18:30", "Dentist", "event", "event"), block("18:00", "18:30", "Yoga", "fixed", "routine"),
            block("18:00", "18:30", "Reading", "area", "reading"))
    assert env.tick("17:56") == []


def test_planner_timezone_decides_what_now_is(env, monkeypatch):
    hour = datetime.now(timezone.utc).hour
    zone = ZoneInfo(f"Etc/GMT{hour - 12:+d}")        # where it is about noon now
    monkeypatch.setattr(bot, "TZ", zone)
    monkeypatch.setattr(bot, "now_local", REAL_NOW)
    local = datetime.now(zone)
    start, later = local + timedelta(minutes=4), local + timedelta(minutes=34)
    env.day(block(start.strftime("%H:%M"), later.strftime("%H:%M"), "Side project"), iso=local.date().isoformat())
    assert len(env.tick()) == 1


REAL_NOW = bot.now_local


def test_one_users_broken_data_does_not_stop_the_others(env):
    with open(os.path.join(bot.DATA_DIR, "config_7.json"), "w") as f:
        f.write("{broken")
    bot._atomic_write(bot._users_path(), [7, UID])
    env.day(SIDE)
    assert len(env.tick("17:55")) == 1


# ── failed sends ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("error,again", [(NetworkError("down"), 1), (TimedOut(), 0), (Forbidden("blocked"), 0),
                                         (BadRequest("bad"), 0)])
def test_retry_only_when_the_message_surely_was_not_delivered(env, error, again):
    env.day(SIDE)
    env.fail = error
    env.tick("17:55")
    env.fail = None
    assert len(env.tick("17:56")) == again


def test_failed_snooze_is_retried_too(env):
    env.day(SIDE)
    env.tap(button(env.tick("17:55")[0].kb, "Snooze"))
    env.fail = NetworkError("down")
    env.tick("18:05")
    env.fail = None
    assert len(env.tick("18:06")) == 1 and env.tick("18:07") == []


# ── buttons ──────────────────────────────────────────────────────────────────

def test_start_shows_a_first_step_and_changes_no_status(env):
    env.day(SIDE)
    e = env.tap(button(env.tick("17:55")[0].kb, "Start"))
    assert "👣" in e.text and env.items()[0]["status"] is None
    assert env.tick("17:57") == []


def test_snooze_comes_back_after_ten_minutes_once(env):
    env.day(SIDE)
    e = env.tap(button(env.tick("17:55")[0].kb, "Snooze"))
    assert "18:05" in e.text
    assert env.tick("18:04") == []
    [again] = env.tick("18:05")
    assert "Side project" in again.text and len(buttons(again.kb)) == 3
    assert env.tick("18:06") == []
    env.tap(button(again.kb, "Snooze"))
    assert len(env.tick("18:16")) == 1


def test_snooze_is_dropped_when_marked_or_started(env):
    env.day(SIDE)
    kb = env.tick("17:55")[0].kb
    env.tap(button(kb, "Snooze"))
    env.tap(f"mk:{TODAY}:0")
    assert env.tick("18:05") == []


def test_snooze_then_start_stays_quiet(env):
    env.day(SIDE)
    kb = env.tick("17:55")[0].kb
    env.tap(button(kb, "Snooze"))
    env.tap(button(kb, "Start"))
    assert env.tick("18:05") == []


def test_snooze_past_the_end_is_refused_and_keeps_the_buttons(env):
    env.day(block("18:00", "18:15", "Side project"))
    kb = env.tick("17:55")[0].kb
    env.at("18:08")
    e = env.tap(button(kb, "Snooze"))
    assert "18:15" in e.text and "Skip" in " ".join(buttons(e.kb))
    assert env.tick("18:14") == []


def test_skip_uses_the_existing_status_and_can_be_undone(env):
    env.day(SIDE)
    e = env.tap(button(env.tick("17:55")[0].kb, "Skip"))
    assert env.items()[0]["status"] == "skipped"
    assert env.tick("17:57") == []
    env.tap(button(e.kb, "Undo"))
    assert env.items()[0]["status"] is None


def test_old_buttons_do_not_overwrite_a_mark(env):
    env.day(SIDE)
    kb = env.tick("17:55")[0].kb
    env.tap(f"mk:{TODAY}:0")
    env.tap(button(kb, "Skip"))
    assert env.items()[0]["status"] == "done"


def test_button_hits_the_right_block_after_ids_changed(env):
    env.day(SIDE)
    kb = env.tick("17:55")[0].kb
    env.day(block("17:00", "17:30", "Walk"), SIDE)
    env.tap(button(kb, "Skip"))
    assert [i["status"] for i in env.items()] == [None, "skipped"]


def test_button_for_a_block_that_is_gone(env):
    env.day(SIDE)
    kb = env.tick("17:55")[0].kb
    env.day(block("20:00", "21:00", "Down time", area="downtime"))
    for word in ("Start", "Snooze", "Skip"):
        e = env.tap(button(kb, word))
        assert "plan" in e.text and not e.kb
    assert env.items()[0]["status"] is None


def test_double_tap_is_harmless(env, monkeypatch):
    env.day(SIDE)
    data = button(env.tick("17:55")[0].kb, "Start")

    async def same(*a, **kw):
        raise BadRequest("Message is not modified")

    async def nothing(*a, **kw):
        pass
    q = NS(data=data, from_user=NS(id=UID), answer=nothing, message=NS(), edit_message_text=same)
    asyncio.run(bot.handle_callback(NS(callback_query=q), env.ctx))


def test_callback_data_fits_telegrams_limit():
    item = block("18:00", "19:30", "Ж" * 200)
    assert len(f"ng:snooze:{nudges.key(TODAY, item)}".encode()) <= 64


# ── re-planning ──────────────────────────────────────────────────────────────

def quiet_life(env, **areas):
    env.setting(fixed=[], areas=areas)


SIDE_AREA = {"label": "Side project", "emoji": "🛠", "hours": 1.5, "block": 90, "when": "evening"}


def test_replanning_does_not_repeat_a_nudge(env):
    quiet_life(env, side=SIDE_AREA)
    bot.make_plan(UID)
    assert len(env.tick("17:55")) == 1
    bot.make_plan(UID)
    assert env.tick("17:56") == []


def test_replanning_moves_the_nudge(env):
    quiet_life(env, side=SIDE_AREA)
    bot.make_plan(UID)
    bot.save_events(UID, [{"id": 1, "title": "Dinner", "date": TODAY, "start": "17:45", "end": "20:00"}])
    bot.make_plan(UID)
    assert ["Dinner" in n.text for n in env.tick("17:40")] == [True]
    assert env.tick("17:55") == []
    [(iso, start)] = [(d, i["start"]) for d, day in bot.load_days(UID).items() for i in day["items"] if i["kind"] == "area"]
    env.at(life.to_hhmm(life.to_min(start) - 3), iso)
    assert "Side project" in env.tick()[0].text


def test_skipped_block_stays_skipped_when_the_day_is_replanned(env):
    quiet_life(env, side=SIDE_AREA)
    bot.make_plan(UID)
    env.tap(button(env.tick("17:55")[0].kb, "Skip"))
    for hm in ("17:58", "18:10", "19:45"):
        env.at(hm)
        bot.make_plan(UID)
        assert [(i["start"], i["status"]) for i in env.items()] == [("18:00", "skipped")], hm


def test_started_block_stays_put_when_the_day_is_replanned(env):
    quiet_life(env, side=SIDE_AREA)
    bot.make_plan(UID)
    env.tap(button(env.tick("17:55")[0].kb, "Start"))
    env.at("18:20")
    bot.make_plan(UID)
    assert [i["start"] for i in env.items()] == ["18:00"]


def test_skipped_task_moves_to_another_day_not_later_today(env):
    quiet_life(env)
    bot.save_tasks(UID, [{"id": 1, "title": "Fix bike", "done": False, "duration_minutes": 30, "category": "personal"}])
    bot.make_plan(UID)
    start = env.items()[0]["start"]
    env.tap(f"ng:skip:{nudges.key(TODAY, env.items()[0])}")
    env.at(life.to_hhmm(life.to_min(start) + 10))
    bot.make_plan(UID)
    assert [i["status"] for i in env.items()] == ["skipped"]
    assert any(i.get("task_id") == 1 for i in env.items("2026-12-15"))


def test_snooze_follows_a_block_the_replan_moved(env):
    quiet_life(env, side=SIDE_AREA)
    bot.make_plan(UID)
    env.tap(button(env.tick("17:55")[0].kb, "Snooze"))
    env.at("18:03")
    bot.make_plan(UID)
    assert env.items()[0]["start"] == "18:03"
    assert len(env.tick("18:05")) == 1
    assert env.tick("18:06") == []


def test_nudged_user_without_a_plan_for_today_gets_one(env):
    quiet_life(env, side=SIDE_AREA)
    assert len(env.tick("17:55")) == 1


# ── settings ─────────────────────────────────────────────────────────────────

def nudges_cmd(env, *args):
    env.ctx.args = list(args)
    asyncio.run(bot.cmd_nudges(env.upd, env.ctx))
    return env.sent[-1]


def test_default_follows_briefs(env):
    env.day(SIDE)
    env.setting(briefs_on=False)
    assert env.tick("17:55") == []
    env.setting(briefs_on=True)
    assert len(env.tick("17:55")) == 1


def test_switching_on_off_and_lead_time(env):
    env.day(SIDE)
    nudges_cmd(env, "off")
    assert env.tick("17:55") == []
    env.setting(briefs_on=False)
    nudges_cmd(env, "on")
    assert "15" in nudges_cmd(env, "15").text
    assert env.tick("17:44") == [] and len(env.tick("17:45")) == 1


# ── the one-time offer after a plan ──────────────────────────────────────────

def plan_a_task(env, text="buy milk"):
    """Say a task, then "just plan it". Returns everything the bot said."""
    return env.press(text) + env.press("just plan it")


def offers(sent):
    return [m for m in sent if m.text == bot.NUDGE_OFFER_TEXT]


@pytest.fixture
def undecided(env, monkeypatch):
    monkeypatch.setattr(bot, "AI_USERS", set())
    env.setting(briefs_on=False)
    return env


def test_first_plan_offers_nudges_and_yes_turns_them_on(undecided):
    env = undecided
    sent = plan_a_task(env)
    assert "Planned" in sent[-2].text and offers(sent) == [sent[-1]]
    env.day(SIDE)
    assert env.tick("17:55") == []              # asking is not switching on
    assert "on, 5 min before" in env.tap(button(sent[-1].kb, "Yes")).text
    assert len(env.tick("17:56")) == 1


def test_no_thanks_keeps_nudges_off(undecided):
    env = undecided
    env.tap(button(plan_a_task(env)[-1].kb, "No"))
    env.day(SIDE)
    assert env.tick("17:55") == [] and bot.load_life(UID)["nudges_on"] is False


def test_offer_comes_once_even_if_ignored(undecided):
    assert len(offers(plan_a_task(undecided))) == 1
    assert offers(plan_a_task(undecided, "call the bank")) == []


def test_offer_also_follows_a_first_appointment(undecided):
    action = {"type": "add_event", "title": "Dentist", "when": {"day": "2026-12-18", "time": "14:00"}, "end_time": "15:00"}
    asyncio.run(bot.run_actions(undecided.upd, undecided.ctx, [action], "dentist"))
    assert len(offers(undecided.sent)) == 1


@pytest.mark.parametrize("chosen", [{"briefs_on": True}, {"nudges_on": True}, {"nudges_on": False}])
def test_no_offer_if_already_on_or_already_chosen(undecided, chosen):
    undecided.setting(**chosen)
    assert offers(plan_a_task(undecided)) == []


@pytest.mark.parametrize("bad", ["0", "61", "soon", "-5"])
def test_bad_lead_time_changes_nothing(env, bad):
    assert "⚠️" in nudges_cmd(env, bad).text
    assert nudges.lead(bot.load_life(UID)) == 5


def test_settings_buttons(env):
    kb = nudges_cmd(env).kb
    env.tap(button(kb, "Turn off"))
    assert not nudges.enabled(bot.load_life(UID))
    env.tap(button(kb, "10"))
    assert nudges.lead(bot.load_life(UID)) == 10


def test_main_registers_one_repeating_nudge_job_and_the_command(monkeypatch):
    made = {}

    def fake_polling(self, **kw):
        made["app"] = self
    monkeypatch.setattr(bot, "BOT_TOKEN", "1:x")
    monkeypatch.setattr(bot.Application, "run_polling", fake_polling)
    bot.main()
    app = made["app"]
    assert len(app.job_queue.get_jobs_by_name("nudges")) == 1
    commands = {c for hs in app.handlers.values() for h in hs for c in getattr(h, "commands", ())}
    assert "nudges" in commands


# ── reply keyboard ───────────────────────────────────────────────────────────

NOW, DAY, ADD, STUCK = bot.KB_NOW, bot.KB_TODAY, bot.KB_ADD, bot.KB_STUCK


def test_what_now_and_today_reuse_the_commands(env):
    env.day(SIDE)
    assert "Next:" in env.press(NOW)[0].text
    assert "Today" in env.press(DAY)[0].text
    assert bot.load_tasks(UID) == []


@pytest.mark.parametrize("label", [NOW, DAY, ADD, STUCK])
def test_presses_keep_pending_questions(env, label):
    env.day(SIDE)
    env.press("Buy milk")
    ask = json.dumps(env.ud["ask"])
    env.ud["confirm"] = {"kind": "done", "ids": [1], "text": "x"}
    env.ud["awaiting"] = "reflection"
    env.press(label)
    assert json.dumps(env.ud["ask"]) == ask and env.ud["confirm"] and env.ud["awaiting"] == "reflection"
    assert len(bot.load_tasks(UID)) == 1 and bot.load_journal(UID) == []


def test_question_can_be_answered_after_a_press(env):
    env.day(SIDE)
    env.press("Buy milk")
    env.press(NOW)
    env.press("high")
    assert bot.load_tasks(UID)[0]["priority"] == "high" and env.ud["ask"]["field"] == "minutes"


def test_confirmation_can_be_answered_after_a_press(env):
    env.day(SIDE)
    bot.save_tasks(UID, [{"id": 1, "title": "Buy milk", "done": False}])
    env.press("done 1")
    env.press(DAY)
    env.press("yes")
    assert bot.load_tasks(UID)[0]["done"]


def test_press_during_journal_mode_is_not_an_entry(env):
    env.day(SIDE)
    env.ud["journal_until"] = bot.now_local() + timedelta(minutes=5)
    env.press(NOW)
    assert bot.load_journal(UID) == [] and env.ud.get("journal_until")


def test_add_then_text_makes_a_task(env, monkeypatch):
    monkeypatch.setattr(bot, "AI_USERS", set())
    [p] = env.press(ADD)
    assert "task" in p.text.lower()
    env.press("Review")                    # on its own this would open the weekly review
    assert [t["title"] for t in bot.load_tasks(UID)] == ["Review"]
    env.press("high")                      # follow-up questions work as usual
    assert bot.load_tasks(UID)[0]["priority"] == "high"


def test_add_wins_over_a_reflection_journal_mode_and_confirmation(env, monkeypatch):
    monkeypatch.setattr(bot, "AI_USERS", set())
    env.ud.update(awaiting="reflection", confirm={"kind": "done", "ids": [9], "text": "x"},
                  journal_until=bot.now_local() + timedelta(minutes=5))
    env.press(ADD)
    env.press("Buy stamps")
    assert [t["title"] for t in bot.load_tasks(UID)] == ["Buy stamps"]
    assert env.ud["awaiting"] == "reflection" and env.ud["confirm"]
    env.press("high")                      # the open question, not the reflection
    assert bot.load_tasks(UID)[0]["priority"] == "high"


def test_add_works_by_voice(env, monkeypatch):
    monkeypatch.setattr(bot, "AI_USERS", set())
    monkeypatch.setattr(bot.voice, "transcribe", lambda *a: "Buy stamps")

    async def download(path):
        pass

    async def get_file():
        return NS(download_to_drive=download)

    async def reply(text, **kw):
        async def edit(t, **kw):
            pass
        return NS(edit_text=edit)
    env.ud["awaiting"] = "reflection"
    env.press(ADD)
    env.msg.voice, env.msg.audio = NS(duration=3, file_size=1000, get_file=get_file), None
    env.msg.reply_text = reply
    asyncio.run(bot.handle_voice(env.upd, env.ctx))
    assert [t["title"] for t in bot.load_tasks(UID)] == ["Buy stamps"]


def test_add_can_be_cancelled_and_expires(env):
    env.press(ADD)
    env.press("never mind")
    assert bot.load_tasks(UID) == []
    env.day(SIDE)
    env.press(ADD)
    env.at("08:30")
    assert "Today" in env.press("what's on today")[0].text


def test_tapping_an_answer_ends_add_mode(env):
    env.press("Buy milk")
    env.press(ADD)
    env.tap(f"as:{bot.load_tasks(UID)[0]['id']}:priority:high")
    env.press("an hour")
    assert len(bot.load_tasks(UID)) == 1 and bot.load_tasks(UID)[0]["duration_minutes"] == 60


def test_crisis_still_comes_first_in_add_mode(env):
    env.press(ADD)
    assert "116 123" in env.press("I want to die")[0].text
    assert bot.load_tasks(UID) == []


def test_start_shows_the_keyboard(env):
    asyncio.run(bot.cmd_start(env.upd, env.ctx))
    kb = env.sent[-1].kb
    assert isinstance(kb, ReplyKeyboardMarkup) and kb.is_persistent and kb.resize_keyboard
    assert [b.text for row in kb.keyboard for b in row] == [NOW, DAY, ADD, STUCK]


def test_existing_users_get_the_keyboard_once(env):
    def interact():
        before = len(env.sent)
        asyncio.run(bot.offer_keyboard(env.upd, env.ctx))
        return env.sent[before:]
    env.fail = NetworkError("down")
    interact()
    env.fail = None
    [m] = interact()
    assert isinstance(m.kb, ReplyKeyboardMarkup)
    assert interact() == []


def test_keyboard_waits_for_onboarding(env):
    os.remove(bot._path(UID, "config"))
    asyncio.run(bot.cmd_start(env.upd, env.ctx))
    before = len(env.sent)
    asyncio.run(bot.offer_keyboard(env.upd, env.ctx))
    assert env.sent[before:] == []
    env.ud["ob"]["step"] = "start_hour"
    env.press("9")
    env.press("17")
    assert isinstance(env.sent[-2].kb, ReplyKeyboardMarkup)      # the time zone question comes last


# ── I'm stuck ────────────────────────────────────────────────────────────────

def test_stuck_shows_one_thing_and_a_tiny_step(env):
    ship_task(env)
    env.day(SIDE, block("20:00", "21:00", "Down time", area="downtime"))
    env.at("18:30")
    [m] = env.press(STUCK)
    assert "Ship landing page" in m.text and "👣" in m.text and "Down time" not in m.text
    assert len(buttons(m.kb)) == 2


def test_stuck_shows_the_next_block_when_free_and_ignores_marked_ones(env):
    env.day({**SIDE, "status": "done"}, block("20:00", "21:00", "Down time", area="downtime"))
    env.at("18:30")
    assert "Down time" in env.press(STUCK)[0].text


def test_stuck_at_work_picks_one_open_work_task(env):
    bot.save_tasks(UID, [{"id": 1, "title": "Budget", "done": True}, {"id": 2, "title": "Email Jo", "done": False}])
    env.day(block("08:30", "16:30", "Work", "fixed", "work"), work_list=[
        {"task_id": 1, "title": "Budget", "minutes": 60, "priority": "high"},
        {"task_id": 2, "title": "Email Jo", "minutes": 10, "priority": "low"}])
    env.at("10:00")
    [m] = env.press(STUCK)
    assert "Email Jo" in m.text and "Budget" not in m.text


def test_stuck_something_else_cycles_and_start_acknowledges(env):
    bot.save_tasks(UID, [{"id": 5, "title": "Water plants", "done": False}])
    ship_task(env)
    env.day(SIDE)
    env.at("18:30")
    [m] = env.press(STUCK)
    second = env.tap(button(m.kb, "else"))
    assert "Water plants" in second.text and "Ship landing page" not in second.text
    assert "Ship landing page" in env.tap(button(second.kb, "else")).text
    assert "👣" in env.tap(button(second.kb, "Start")).text


def test_stuck_start_silences_the_nudge(env):
    env.day(SIDE)
    env.at("17:56")
    env.tap(button(env.press(STUCK)[0].kb, "Start"))
    assert env.tick("17:57") == []


def test_stuck_start_on_something_hours_away_keeps_its_nudge(env):
    env.day(SIDE)
    env.at("10:00")
    env.tap(button(env.press(STUCK)[0].kb, "Start"))
    assert len(env.tick("17:55")) == 1


def test_stuck_with_nothing_planned_still_helps(env):
    env.day()
    [m] = env.press(STUCK)
    assert "👣" in m.text and m.kb is None


def test_tiny_steps():
    assert "number" in nudges.tiny_step("Call the bank")
    assert "subject" in nudges.tiny_step("Email the landlord")
    assert nudges.tiny_step("Exercise", "exercise") != nudges.tiny_step("Something odd")
    assert "number" not in nudges.tiny_step("Recall notes")
    assert all(len(s) < 110 for s in nudges.ALL_STEPS)


def test_help_mentions_the_new_things():
    assert "/nudges" in bot.HELP_TEXT and faq.find("nudges") and "I'm stuck" in faq.page("nudges")


# ── things that go together with the above ───────────────────────────────────

def test_what_now_leaves_out_a_skipped_block(env):
    env.day({**SIDE, "status": "skipped"}, block("20:00", "21:00", "Down time", area="downtime"))
    env.at("18:30")
    text = env.press(NOW)[0].text
    assert "Side project" not in text and "Down time" in text


def test_giving_a_skipped_task_a_new_time_today_works(env):
    quiet_life(env)
    bot.save_tasks(UID, [{"id": 1, "title": "Fix bike", "done": False, "duration_minutes": 30,
                          "category": "personal", "day": TODAY, "time": "09:00"}])
    bot.make_plan(UID)
    env.tap(button(env.tick("08:55")[0].kb, "Skip"))
    env.press("move 1 to today at 8 pm")
    assert [(i["start"], i["status"]) for i in env.items()] == [("20:00", None)]
    assert len(env.tick("19:55")) == 1


def test_a_command_or_another_button_ends_add_mode(env):
    env.day(SIDE)
    env.press(ADD)
    asyncio.run(bot.end_add(env.upd, env.ctx))
    assert not bot.is_adding(env.ud)
    env.press(ADD)
    env.press(NOW)
    assert not bot.is_adding(env.ud)


def test_done_block_today_counts_towards_the_weekly_target():
    area = {"side": SIDE_AREA}
    lf = {**life.merge_life(None), "fixed": [], "areas": area}
    done = {**SIDE, "status": "done"}
    now = datetime.fromisoformat(f"{TODAY}T20:00")
    plan = life.build_plan(now.date(), lf, [], [], now=now, kept=[done])
    assert [i["status"] for d in plan["days"] for i in d["items"]] == ["done"]


def test_stuck_button_from_an_old_message(env):
    env.day(SIDE)
    env.at("18:30")
    [m] = env.press(STUCK)
    env.day(block("18:15", "19:00", "Walk"))
    assert "Walk" in env.tap(button(m.kb, "Start")).text


def side_task(i, title, **kw):
    return {"id": i, "title": title, "done": False, "duration_minutes": 30, "category": "side", **kw}


def test_side_tasks_are_not_put_on_a_skipped_block(env):
    quiet_life(env, side={**SIDE_AREA, "hours": 3})
    bot.save_tasks(UID, [side_task(1, "Login")])
    bot.make_plan(UID)
    env.tap(button(env.tick("17:55")[0].kb, "Skip"))
    bot.make_plan(UID)
    by_day = [i for d in bot.load_days(UID).values() for i in d["items"]]
    assert [i["tasks"] for i in by_day] == [["Login"], ["Login"]] and by_day[0]["status"] == "skipped"


def test_replanning_does_not_repeat_tasks_on_a_started_block(env):
    quiet_life(env, side={**SIDE_AREA, "hours": 3})
    bot.save_tasks(UID, [side_task(1, "Login")])
    bot.make_plan(UID)
    env.tap(button(env.tick("17:55")[0].kb, "Start"))
    env.at("18:10")
    bot.make_plan(UID)
    bot.make_plan(UID)
    assert [i["tasks"] for d in bot.load_days(UID).values() for i in d["items"]] == [["Login"], []]


def test_finished_side_task_is_not_suggested(env):
    bot.save_tasks(UID, [side_task(1, "Fix login", done=True), side_task(2, "Write docs")])
    env.day({**SIDE, "tasks": ["Fix login", "Write docs"]})
    [n] = env.tick("17:55")
    assert "Write docs" in n.text and "Fix login" not in n.text
    assert "Fix login" not in env.press(STUCK)[0].text
    assert "Fix login" not in env.tap(button(n.kb, "Start")).text


@pytest.mark.parametrize("status", ["done", "skipped"])
def test_stuck_leaves_out_tasks_marked_today(env, status):
    bot.save_tasks(UID, [{"id": 1, "title": "Pay rent", "done": False}])
    env.day(block("09:00", "09:30", "Pay rent", "task", "personal", task_id=1, status=status))
    assert "Pay rent" not in env.press(STUCK)[0].text


@pytest.mark.parametrize("text", ["Call home", "Review emails"])
def test_add_is_not_swallowed_by_an_open_question(env, text):
    env.press("Buy milk")
    env.press(ADD)
    env.press(text)
    assert len(bot.load_tasks(UID)) == 2


def test_message_after_a_crisis_in_add_mode_is_not_forced_into_a_task(env):
    env.press(ADD)
    env.press("I want to die")
    assert not bot.is_adding(env.ud)


def test_finished_task_does_not_hold_its_started_slot(env):
    quiet_life(env)
    bot.save_tasks(UID, [{"id": 1, "title": "Fix bike", "done": False, "duration_minutes": 120,
                          "category": "personal", "day": TODAY, "time": "18:00"}])
    bot.make_plan(UID)
    env.tap(button(env.tick("17:55")[0].kb, "Start"))
    env.at("18:20")
    bot.complete_tasks(UID, [1])
    bot.make_plan(UID)
    assert env.items() == []


def test_new_block_never_inherits_a_skip(env):
    quiet_life(env, downtime={"label": "Down", "emoji": "x", "hours": 10, "block": 60, "when": "evening"})
    env.at("20:00")
    env.day(block("20:00", "21:00", "Down", area="downtime", status="skipped"))
    bot.make_plan(UID)
    starts = [i["start"] for i in env.items()]
    assert len(starts) == len(set(starts)) and [i["status"] for i in env.items()].count("skipped") == 1


def test_old_undo_does_not_reopen_a_done_block(env):
    env.day(SIDE)
    undo = button(env.tap(button(env.tick("17:55")[0].kb, "Skip")).kb, "Undo")
    env.tap(f"mk:{TODAY}:0")      # skipped → not marked
    env.tap(f"mk:{TODAY}:0")      # → done
    assert "already" in env.tap(undo).text and env.items()[0]["status"] == "done"


# ── the real library, with only the network replaced ─────────────────────────

class FakeTelegram(BaseRequest):
    def __init__(self):
        self.calls = []

    read_timeout = 1

    async def initialize(self):
        pass

    async def shutdown(self):
        pass

    async def do_request(self, url, method, request_data=None, **kw):
        name, params = url.rsplit("/", 1)[1], dict(request_data.parameters) if request_data else {}
        self.calls.append((name, params))
        if name == "getMe":
            result = {"id": 1, "is_bot": True, "first_name": "b", "username": "b"}
        elif name in ("sendMessage", "editMessageText"):
            result = {"message_id": len(self.calls), "date": 0, "chat": {"id": UID, "type": "private"}, "text": "x"}
        else:
            result = True
        return 200, json.dumps({"ok": True, "result": result}).encode()


def test_whole_app_presses_nudges_and_keyboard(env, monkeypatch):
    """main()'s own handlers and job queue: a press, the one-time keyboard, a nudge and its Start button."""
    made, net = {}, FakeTelegram()
    build = bot.Application.builder
    monkeypatch.setattr(bot, "BOT_TOKEN", "1:x")
    monkeypatch.setattr(bot.Application, "builder", lambda: build().request(net).get_updates_request(FakeTelegram()))
    monkeypatch.setattr(bot.Application, "run_polling", lambda self, **kw: made.update(app=self))
    bot.main()
    app = made["app"]
    env.day(SIDE)
    env.at("17:55")
    who = {"id": UID, "is_bot": False, "first_name": "A"}
    chat = {"id": UID, "type": "private"}

    def message(n, text):
        return {"update_id": n, "message": {"message_id": n, "date": 0, "chat": chat, "from": who, "text": text}}

    def texts(method="sendMessage"):
        return [p["text"] for name, p in net.calls if name == method]

    async def go():
        async with app:
            await app.post_init(app)
            await app.process_update(Update.de_json(message(1, NOW), app.bot))
            assert len(texts()) == 2 and "Next:" in texts()[0] and "quick buttons" in texts()[1]
            await app.process_update(Update.de_json(message(2, DAY), app.bot))
            assert len(texts()) == 3
            [job] = app.job_queue.get_jobs_by_name("nudges")
            job.schedule_removal()
            for delay in (0, 0.2):
                app.job_queue.run_once(bot.nudge_tick, delay)
            await app.job_queue.start()
            await asyncio.sleep(0.6)
            await app.job_queue.stop()
            assert len(texts()) == 4 and "in 5 min" in texts()[3]
            kb = net.calls[-1][1]["reply_markup"]["inline_keyboard"]
            await app.process_update(Update.de_json({"update_id": 3, "callback_query": {
                "id": "1", "from": who, "chat_instance": "1", "data": kb[0][0]["callback_data"],
                "message": message(9, "x")["message"]}}, app.bot))
            assert "👣" in texts("editMessageText")[0]
    asyncio.run(go())
    assert bot.load_tasks(UID) == [] and env.items()[0]["started"] == "17:55"


def test_appointment_without_claude_is_pinned_in_the_plan(env, monkeypatch):
    """The README and /faq voice example, for someone who isn't in AI_USERS."""
    monkeypatch.setattr(bot, "AI_USERS", set())
    asyncio.run(bot.process_input(env.upd, env.ctx, "Dentist on Friday from 2 to 3"))
    (event,) = bot.load_events(UID)
    assert (event["title"], event["start"], event["end"]) == ("Dentist", "14:00", "15:00")
    assert bot.load_tasks(UID) == []
    assert any("Dentist" in m.text and "14:00–15:00" in m.text for m in env.sent)
    items = bot.load_days(UID)[event["date"]]["items"]
    assert [(i["start"], i["end"]) for i in items if "Dentist" in i["title"]] == [("14:00", "15:00")]


def test_calendar_date_without_claude_lands_on_that_date(env, monkeypatch):
    """It used to drop "5 January" and plan the appointment today or tomorrow at 3."""
    monkeypatch.setattr(bot, "AI_USERS", set())
    target = bot.now_local().date() + timedelta(days=60)
    said = f"{target.day} {target:%B}"
    asyncio.run(bot.process_input(env.upd, env.ctx, f"Passport photo on {said} at 3pm"))
    (task,) = bot.load_tasks(UID)
    assert (task["title"], task["day"], task["time"]) == ("Passport photo", target.isoformat(), "15:00")
    asyncio.run(bot.process_input(env.upd, env.ctx, "just plan it"))
    assert not any("Passport" in i["title"] for d in bot.load_days(UID).values() for i in d["items"])
    plan = bot.make_plan(UID, target)                    # when that week is planned
    assert [(i["start"], i["title"]) for i in plan["days"][0]["items"] if i.get("task_id") == task["id"]] == [
        ("15:00", "Passport photo")]
