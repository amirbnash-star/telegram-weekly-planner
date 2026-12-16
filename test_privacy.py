"""/privacy: says plainly what is kept, where, and whether anything goes to Claude for this person."""

import bot
import faq
from test_timezones import AWAY, chat, env  # noqa: F401  (pytest fixtures)


def notice(said):
    """The /privacy reply (a first message may also get the quick-buttons offer)."""
    found = [s for s in said if "Your data" in s]
    assert len(found) == 1
    return found[0]


def test_without_claude_it_says_nothing_is_sent_to_claude(chat):
    said = notice(chat("/privacy"))
    assert "Claude is off for your account" in said and "nothing you send goes to Claude" in said
    assert "computer that runs this bot" in said and "deleted" in said      # files kept there; voice deleted
    assert "Anthropic" not in said


def test_with_claude_it_says_what_is_sent_and_to_whom(chat, monkeypatch):
    monkeypatch.setattr(bot, "AI_USERS", {AWAY})
    said = notice(chat("/privacy"))
    assert "Claude is on for your account" in said and "Anthropic" in said
    for what in ("journal", "/coach", "review"):
        assert what in said
    assert "https://www.anthropic.com/legal/privacy" in said


def test_it_says_how_to_remove_things_and_works_before_setup(chat):
    said = notice(chat("/privacy"))
    assert "/delete" in said and "/journal delete" in said
    assert not bot.load_tasks(AWAY)                 # reading the notice stores nothing new


def test_it_can_be_found():
    assert "/privacy" in bot.HELP_TEXT
    assert "/privacy" in faq.INTRO
