"""Journal: routing, saving, safety and the weekly summary, with a fake Telegram and a fake Claude."""

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

import pytest

import bot
import faq
import journal as j
import understand

UID = 42
AI = {"reply": "That sounds heavy. <One> thing only.", "mood": 2, "energy": 1, "focus": 0,
      "struggles": ["starting", "overwhelm", "made-up"], "helped": "", "next_step": "Open the laptop", "minutes": 5}


class Msg:
    def __init__(self, log):
        self.log = log

    async def reply_text(self, text, **kw):
        self.log.append((text, kw.get("reply_markup")))
        return Msg(self.log)

    edit_text = reply_text

    async def delete(self):
        pass


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(bot, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(bot, "AI_USERS", {UID})
    bot._ai_usage.clear()
    calls = {"reply": [], "week": [], "parse": []}

    async def reply(text, ctx):
        calls["reply"].append((text, ctx))
        return dict(AI)

    async def week(payload):
        calls["week"].append(payload)
        return {"noticed": ["Mornings are hard"], "worked": [], "next_week": ["Start at 10"], "watch_for": ""}

    async def parse(text, ctx):
        calls["parse"].append(text)
        return calls.get("actions")
    monkeypatch.setattr(bot.coach, "journal_reply", reply)
    monkeypatch.setattr(bot.coach, "journal_week", week)
    monkeypatch.setattr(bot.coach, "parse_request", parse)
    log, ud = [], {}

    async def send(*a, **kw):
        log.append((kw.get("text") or a[-1], kw.get("reply_markup")))
        return Msg(log)
    ctx = NS(user_data=ud, args=[], bot=NS(send_message=send), application=NS(job_queue=None))
    upd = NS(effective_user=NS(id=UID), message=Msg(log))
    return NS(calls=calls, log=log, ud=ud, ctx=ctx, upd=upd,
              say=lambda t: asyncio.run(bot.process_input(upd, ctx, t)))


def test_prefix_and_commands():
    assert j.strip_prefix("Journal: today was hard") == "today was hard"
    assert j.strip_prefix("Dear diary, I slept badly") == "I slept badly"
    assert j.strip_prefix("Journal club on Friday at 3") is None
    assert j.strip_prefix("Call the bank") is None
    assert j.command("journal") == "write"
    assert j.command("Show me my journal.") == "log"
    assert j.command("my journal week") == "week"
    assert j.command("journal: the week was awful") is None


@pytest.mark.parametrize("text", ["I'm overwhelmed", "I’m so tired today", "I feel really anxious", "honestly, I can't focus",
                                  "I can't get started", "I've been struggling"])
def test_feelings(text):
    assert j.sounds_like_feeling(text)


@pytest.mark.parametrize("text", ["I'm going to the gym at 5", "call the stressed plumber", "I need to buy milk", "done 2 and 5",
                                  "I can't make it on Friday"])
def test_not_feelings(text):
    assert not j.sounds_like_feeling(text)


def test_crisis_words():
    for t in ("I want to die", "I keep thinking about suicide", "I don't want to be here anymore", "I might hurt myself"):
        assert j.is_crisis(t), t
    for t in ("this deadline is killing me", "kill the old server", "I'm dead tired", "end the meeting at 4"):
        assert not j.is_crisis(t), t


def test_prefix_saves_and_replies(env):
    env.say("Journal: I sat down and two hours vanished")
    [e] = bot.load_journal(UID)
    assert e["text"] == "I sat down and two hours vanished"
    assert e["struggles"] == ["starting", "overwhelm"] and e["focus"] == 0
    text, kb = env.log[-1]
    assert "&lt;One&gt;" in text and "Open the laptop" in text
    assert kb.inline_keyboard[0][0].callback_data == "jr:add:1"
    assert bot.load_tasks(UID) == []


def test_journal_mode_takes_the_next_message_once(env):
    env.say("journal")
    assert not env.calls["reply"]
    env.say("call the bank made me anxious")
    assert len(bot.load_journal(UID)) == 1 and not env.calls["parse"]
    env.calls["actions"] = []
    env.say("something else entirely here")
    assert len(bot.load_journal(UID)) == 1


def test_journal_mode_expires(env):
    env.ud["journal_until"] = bot.now_local() - timedelta(minutes=1)
    env.say("done 1")
    assert bot.load_journal(UID) == []


def test_short_feeling_and_claude_journal_action(env):
    env.say("I'm overwhelmed")
    assert len(bot.load_journal(UID)) == 1
    env.calls["actions"] = [{"type": "journal"}]
    env.say("today went sideways after that meeting")
    assert len(bot.load_journal(UID)) == 2
    assert understand.clean_ai_actions([{"type": "journal"}], 0, bot.now_local().date()) == [{"type": "journal"}]


def test_kept_when_claude_is_down_or_not_allowed(env, monkeypatch):
    async def down(*a):
        return None
    monkeypatch.setattr(bot.coach, "journal_reply", down)
    env.say("Journal: rough day")
    monkeypatch.setattr(bot, "AI_USERS", set())
    env.say("Journal: still rough")
    assert [e["text"] for e in bot.load_journal(UID)] == ["rough day", "still rough"]
    assert "Saved" in env.log[-1][0]


def test_crisis_gets_contacts_without_claude(env):
    env.ud["journal_until"] = bot.now_local() + timedelta(minutes=5)
    env.say("I don't want to live")
    assert "116 123" in env.log[-1][0] and "999" in env.log[-1][0]
    assert not env.calls["reply"] and not env.calls["parse"]
    text = asyncio.run(bot.journal_week_text(UID))
    assert "116 123" in text and not env.calls["week"]


def test_add_step_once_and_delete(env):
    env.say("Journal: stuck")
    shown = []

    async def edit(*a, **kw):
        shown.append(a)
    q = NS(edit_message_text=edit, edit_message_reply_markup=edit)
    asyncio.run(bot.journal_callback(q, UID, "jr:add:1"))
    asyncio.run(bot.journal_callback(q, UID, "jr:add:1"))
    [t] = bot.load_tasks(UID)
    assert t["title"] == "Open the laptop" and t["duration_minutes"] == 5
    asyncio.run(bot.journal_callback(q, UID, "jr:del:1"))
    assert bot.load_journal(UID) == []


def test_week(env):
    assert asyncio.run(bot.journal_week_text(UID)) is None
    env.say("Journal: slow start")
    old = dict(bot.load_journal(UID)[0], id=99, at=(bot.now_local() - timedelta(days=9)).strftime("%Y-%m-%dT%H:%M"))
    bot.save_journal(UID, [old] + bot.load_journal(UID))
    text = asyncio.run(bot.journal_week_text(UID))
    assert "Start at 10" in text and "1 entries" not in text
    assert len(env.calls["week"][0]["entries"]) == 1
    assert bot.load_journal_weeks(UID)[0]["result"]["next_week"] == ["Start at 10"]


def test_command_log_and_delete(env):
    env.ctx.args = ["I", "feel", "fine"]
    asyncio.run(bot.cmd_journal(env.upd, env.ctx))
    env.ctx.args = ["log"]
    asyncio.run(bot.cmd_journal(env.upd, env.ctx))
    assert "I feel fine" in env.log[-1][0]
    env.ctx.args = ["delete", "1"]
    asyncio.run(bot.cmd_journal(env.upd, env.ctx))
    assert bot.load_journal(UID) == []


def test_faq_page():
    assert faq.find("diary") == "journal" and len(faq.page("journal")) < 3500


def test_day_part():
    assert j.day_part("2026-12-14T02:10") == "night" and j.day_part("2026-12-14T09:00") == "morning"
    assert datetime.fromisoformat("2026-12-14T09:00")


def test_crisis_beats_a_pending_reflection(env):
    env.ud["awaiting"] = "reflection"
    env.upd.message.text = "I want to die"
    asyncio.run(bot.handle_text(env.upd, env.ctx))
    assert "116 123" in env.log[-1][0] and env.ud["awaiting"] == "reflection"
