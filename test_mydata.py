"""/mydata: only this person's files, a full copy, and a delete that stays deleted.

Updates go through the real handlers from main(); only the network is faked.
"""

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace as NS

import pytest
from telegram import Update
from telegram.ext import Application
from telegram.request import BaseRequest

import bot
import mydata

UID, OTHER = 42, 142      # OTHER ends with UID: names must match exactly
USER = {"id": UID, "is_bot": False, "first_name": "A"}


class FakeTelegram(BaseRequest):
    def __init__(self):
        self.calls = []

    read_timeout = 5

    async def initialize(self):
        pass

    async def shutdown(self):
        pass

    async def do_request(self, url, method, request_data=None, **kw):
        name = url.rsplit("/", 1)[1]
        params = dict(request_data.parameters) if request_data else {}
        files = [f for f in (request_data.multipart_data or {}).values()] if request_data else []
        self.calls.append((name, params, files))
        if name == "getMe":
            result = {"id": 1, "is_bot": True, "first_name": "B", "username": "b_bot"}
        elif name in ("answerCallbackQuery", "setMyCommands"):
            result = True
        else:
            result = {"message_id": 9, "date": 0, "chat": {"id": UID, "type": "private"}, "text": "x"}
        return 200, json.dumps({"ok": True, "result": result}).encode()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(bot, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(bot, "BOT_TOKEN", "1:test")
    monkeypatch.setattr(bot, "AI_USERS", set())
    net, built = FakeTelegram(), []
    builder = Application.builder
    monkeypatch.setattr(bot.Application, "builder",
                        staticmethod(lambda: builder().request(net).get_updates_request(FakeTelegram())))
    monkeypatch.setattr(bot.Application, "run_polling", lambda self, **kw: built.append(self))
    bot.main()
    app = built[0]

    def send(*steps):
        async def go():
            await app.initialize()
            for n, s in enumerate(steps):
                msg = {"message_id": n + 1, "date": 0, "chat": {"id": UID, "type": "private"}, "text": s}
                if s.startswith("/"):
                    raw = {"message": msg | {"from": USER, "entities": [{"type": "bot_command", "offset": 0, "length": len(s)}]}}
                else:
                    raw = {"callback_query": {"id": "1", "from": USER, "chat_instance": "1", "data": s, "message": msg}}
                await app.process_update(Update.de_json({"update_id": n} | raw, app.bot))
        asyncio.run(go())
        return net.calls

    def texts():
        return "\n---\n".join(p.get("text", "") for _, p, _ in net.calls)
    return NS(app=app, send=send, calls=net.calls, texts=texts, dir=tmp_path)


def fill(uid):
    bot.register_user(uid)
    bot.save_config(uid, {"life": {"briefs_on": True}})
    bot.save_tasks(uid, [{"id": 1, "title": f"secret of {uid}", "done": False}])
    bot.save_journal(uid, [{"id": 1, "at": bot.now_local().isoformat(), "text": "café", "struggles": []}])
    bot.make_plan(uid)
    bot._atomic_write(bot._path(uid, "journal_weeks"), [{"on": "2026-12-14", "result": {"next_week": []}}])
    bot._atomic_write(bot._path(uid, "added_later"), {"a": 1})


def names(env, uid):
    return {p.name for p in env.dir.iterdir() if p.name.endswith(f"_{uid}.json")}


def test_shows_what_is_stored(env, monkeypatch):
    fill(UID)
    env.send("/mydata")
    text = env.texts()
    assert "• 1 task\n" in text and "• 1 journal entry\n" in text and "planning records" in text
    assert "Claude is off" in text
    monkeypatch.setattr(bot, "AI_USERS", {UID})
    assert "Claude is on" in bot.mydata_text(UID)


def test_download_has_everything_and_nobody_elses(env):
    fill(UID)
    fill(OTHER)
    env.send("md:get")
    [(_, params, files)] = [c for c in env.calls if c[0] == "sendDocument"]
    assert params["chat_id"] == UID
    doc = json.loads(files[0][1])
    assert {"tasks", "journal", "journal_weeks", "days", "config", "schedule", "added_later"} <= set(doc)
    assert doc["tasks"][0]["title"] == "secret of 42" and doc["journal"][0]["text"] == "café"
    assert "secret of 142" not in json.dumps(doc)


def test_delete_needs_confirmation(env):
    fill(UID)
    before = names(env, UID)
    env.send("md:ask", "md:keep")
    assert names(env, UID) == before and UID in bot.get_all_users()


def test_delete_removes_only_this_user_and_their_jobs(env):
    fill(UID)
    fill(OTHER)
    others = names(env, OTHER)
    for uid in (UID, OTHER):
        bot.schedule_user_jobs(env.app.job_queue, uid)
    env.app.user_data[UID]["awaiting"] = "reflection"
    bot._ai_usage[(UID, "today", "coach")] = 25
    env.send("md:ask", "md:erase")
    assert names(env, UID) == set() and names(env, OTHER) == others
    assert bot.get_all_users() == [OTHER]
    live = [j.name for j in env.app.job_queue.jobs() if not j.removed]
    assert not any(n.startswith(f"u{UID}:") for n in live) and any(n.startswith(f"u{OTHER}:") for n in live)
    assert env.app.user_data[UID] == {}
    assert bot._ai_usage.pop((UID, "today", "coach")) == 25      # no fresh Claude allowance
    env.send("/mydata")
    assert "nothing stored" in env.texts()
    assert names(env, UID) == set() and UID not in bot.get_all_users()


def test_start_works_again_after_delete(env):
    fill(UID)
    env.send("md:erase", "/start")
    assert "Welcome" in env.texts()


def test_someone_who_only_pressed_start_can_delete(env):
    bot.register_user(UID)
    assert "your Telegram ID" in bot.mydata_text(UID)
    env.send("md:erase")
    assert bot.mydata_text(UID) is None


def test_delete_while_claude_writes_the_weekly_summary(env, monkeypatch):
    fill(UID)
    monkeypatch.setattr(bot, "AI_USERS", {UID})

    async def week(payload):
        mydata.erase(bot.DATA_DIR, UID)
        return {"noticed": ["x"], "worked": [], "next_week": [], "watch_for": ""}
    monkeypatch.setattr(bot.coach, "journal_week", week)
    assert asyncio.run(bot.journal_week_text(UID)) is None
    assert names(env, UID) == set()


def test_sunday_job_skips_someone_deleted_part_way(env, monkeypatch):
    monkeypatch.setattr(bot, "now_local", lambda: datetime(2026, 12, 13, 20, 5))      # a Sunday
    fill(OTHER)
    fill(UID)
    sent = []

    async def send_message(*a, **kw):
        sent.append(kw.get("chat_id", a[0] if a else None))
        bot.unregister_user(UID)
        mydata.erase(bot.DATA_DIR, UID)
    asyncio.run(bot.weekly_plan_job(NS(bot=NS(send_message=send_message))))
    assert set(sent) == {OTHER} and names(env, UID) == set()


def test_unreadable_file_is_still_copied_and_deleted(env):
    fill(UID)
    (env.dir / f"tasks_{UID}.json").write_text("{broken")
    assert mydata.collect(bot.DATA_DIR, UID)["tasks"] == "{broken"
    text = bot.mydata_text(UID)
    assert "tasks" not in text and "planning records" in text
    env.send("md:erase")
    assert names(env, UID) == set()
