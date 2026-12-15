"""People without Claude can say they'd use it; people over the limit are told it's back tomorrow."""

import asyncio
import json
import os
from types import SimpleNamespace as NS

import pytest
from telegram import InlineKeyboardButton, InlineKeyboardMarkup

import bot

UID = 42


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(bot, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(bot, "AI_USERS", set())
    monkeypatch.setattr(bot, "_ai_usage", bot.defaultdict(int))
    sent = []

    async def reply(text, **kw):
        sent.append(NS(text=text, kb=kw.get("reply_markup")))
        return NS(edit_text=reply)
    return NS(sent=sent, msg=NS(reply_text=reply), mp=monkeypatch, dir=tmp_path)


def buttons(kb):
    return [b.callback_data for row in (kb.inline_keyboard if kb else []) for b in row]


def tap(env, data, kb):
    edits = []

    async def edit_markup(reply_markup=None):
        edits.append(reply_markup)

    async def nothing(*a, **kw):
        pass
    q = NS(data=data, from_user=NS(id=UID), answer=nothing, edit_message_reply_markup=edit_markup,
           message=NS(reply_markup=kb, reply_text=env.msg.reply_text))
    asyncio.run(bot.handle_callback(NS(callback_query=q), NS(user_data={})))
    return edits[-1]


def interest():
    with open(bot._path(UID, "coaching_interest")) as f:
        return json.load(f)


def test_coach_without_claude_offers_the_button(env):
    asyncio.run(bot.coach_answer(env.msg, UID, "why do I skip exercise?"))
    reply = env.sent[-1]
    assert "isn't switched on" in reply.text
    assert buttons(reply.kb) == ["want_ai:coach"]


def test_tapping_records_interest_once_per_person(env):
    asyncio.run(bot.coach_answer(env.msg, UID, "help"))
    kb = env.sent[-1].kb
    assert tap(env, "want_ai:coach", kb) is None          # button goes away
    assert env.sent[-1].text == "Thanks, noted."
    tap(env, "want_ai:review", kb)
    assert env.sent[-1].text == "Already noted, thanks."
    rec = interest()
    assert rec["taps"] == 2 and rec["from"] == ["/coach", "weekly review"]
    assert rec["first"] <= rec["last"]
    # one file per person, named like the rest of their data
    assert os.listdir(env.dir) == [f"coaching_interest_{UID}.json"]


def test_tap_keeps_the_other_buttons(env):
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("🙋", callback_data="want_ai:review")],
                               [InlineKeyboardButton("📅 Plan next week", callback_data="plan_next")]])
    left = tap(env, "want_ai:review", kb)
    assert buttons(left) == ["plan_next"]


def test_unknown_source_is_stored_as_other(env):
    bot.record_coaching_interest(UID, "made-up")
    assert interest()["from"] == ["other"]


def test_claude_users_over_the_limit_get_no_button(env):
    env.mp.setattr(bot, "AI_USERS", {UID})
    env.mp.setattr(bot, "AI_DAILY_LIMIT", 0)
    asyncio.run(bot.coach_answer(env.msg, UID, "help"))
    reply = env.sent[-1]
    assert "back tomorrow" in reply.text and reply.kb is None
    assert not os.path.exists(bot._path(UID, "coaching_interest"))


def test_button_data_fits_telegrams_limit():
    for source in bot.WANT_AI_FROM:
        assert len(f"want_ai:{source}".encode()) <= 64


def test_review_without_claude_offers_the_button_and_keeps_plan_next(env):
    ud = {"review2": {"week": "2026-12-07", "items": [], "ratings": {}}}
    asyncio.run(bot.finish_review(env.msg, UID, ud, "ok week"))
    reply = env.sent[-1]
    assert reply.text.startswith("Saved your review. Claude coaching isn't switched on")
    assert buttons(reply.kb) == ["want_ai:review", "plan_next"]


def test_tap_on_a_message_too_old_to_edit_still_counts(env):
    async def nothing(*a, **kw):
        pass
    q = NS(data="want_ai:coach", from_user=NS(id=UID), answer=nothing, edit_message_reply_markup=nothing,
           message=NS(chat=NS(id=UID)))   # like telegram.InaccessibleMessage: no reply_markup, no reply_text
    asyncio.run(bot.handle_callback(NS(callback_query=q), NS(user_data={})))
    assert interest()["taps"] == 1
