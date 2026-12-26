# Telegram Weekly Planner Bot

An ADHD-friendly Telegram planner for your whole week: tasks (typed or spoken),
fixed work hours and routines, time for your partner, family, exercise, a side
project and down time, daily check-ins, and a weekly review where Claude suggests
changes to your habits and schedule. Multi-user — everyone who starts
the bot gets their own private space.

---

## Quick Setup

### 1 — Create your bot

1. Open Telegram → message **@BotFather**
2. Send `/newbot` and follow the prompts
3. Copy the **API token** (looks like `123456:ABCdef...`)

### 2 — Set your token

The bot reads its token from the `BOT_TOKEN` environment variable:

```bash
export BOT_TOKEN="your_token_here"
```

### 3 — Install dependencies

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

### 4 — Run the bot

```bash
.venv/bin/python bot.py
```

### 5 — Auto-start on boot (Linux)

The service file expects the repo at `~/telegram-planner` with its `.venv` from step 3.
If yours is elsewhere, edit the three `%h/telegram-planner` paths in `telegram-planner.service`.

```bash
# Settings live outside the repo, readable only by you (one VAR=value per line, no "export")
mkdir -p ~/.config/telegram-planner
install -m 600 /dev/null ~/.config/telegram-planner/env
echo 'BOT_TOKEN=your_token_here' >> ~/.config/telegram-planner/env
# Add AI_USERS=..., ANTHROPIC_API_KEY=... and other settings from "Configuration" the same way

# Install and start the systemd user service
mkdir -p ~/.config/systemd/user
cp telegram-planner.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now telegram-planner

# Keep it running after you log out and start it at boot, not at login
loginctl enable-linger "$USER"
```

Service logs: `journalctl --user -u telegram-planner -f`.
It restarts 10 seconds after a crash, and gives up after 5 failed starts in 10 minutes
(usually a wrong `BOT_TOKEN`; fix it, then `systemctl --user restart telegram-planner`).

---

## Inviting others

Share your bot's Telegram link: `t.me/YourBotUsername`

Anyone who opens it and sends `/start` gets their own **completely private**
task list, schedule, and config. Data is stored separately per user in the
`data/` folder keyed by Telegram user ID.

---

## Onboarding

New users pick their work days, work hours and time zone (tap the button that shows
your time, or type a city). The bot then adds starter life areas (partner time, family, exercise, side project, down time) and routines
(morning routine, wind-down) that you can change any time. Setup ends by asking for your first
two or three tasks (say or type them), so the first plan comes straight away. `/start` shows every command.

---

## Voice first

Hold the mic and talk. Typing works the same way.

- **Add and plan:** “Call the plumber tomorrow at 9, it's urgent, and book a haircut Saturday afternoon” becomes
  two tasks with the details you said filled in. The bot then asks only what's missing, one question at a time
  (priority → how long → what kind → when), and you answer by voice, typing or a button. “skip” skips one
  question; “just plan it” stops the questions. Then the week is re-planned and the bot says where each task went.
  Tap ↩️ Undo if it got something wrong.
- **Appointments:** “Dentist on Friday from 2 to 3” is pinned in the plan.
- **Dates:** “Passport photo on 5 January at 3”, “tax return by January 31”. Name the month: “5/1” isn't understood
  without Claude.
- **Finish, remove, change:** “done 2 and 5”, “I called the bank”, “delete 3” (confirm with “yes”),
  “make 3 high priority”, “move 4 to Friday”, “task 2 takes two hours”.
- **Look:** “show my list”, “what's on today”, “what now”, “plan my week”, “plan next week”, “weekly review”.
- **Ask:** “how do I stop skipping the gym?” goes to Claude.

Speech is transcribed on your machine (faster-whisper). Longer notes are understood by Claude (for `AI_USERS`,
up to `AI_PARSE_DAILY_LIMIT` a day); short ones, and everything when Claude isn't available, are understood by
simple rules in `understand.py`. A task with a day and time is pinned there; one with just a day is planned on
that day (before life areas take the time); a part of the day (“evening”) is respected.

## ADHD journal

`/journal`, or start a voice note with “Journal: …”, or just say how you feel (“I'm overwhelmed and can't start”).
The entry is saved, Claude replies to that moment, and any tiny next step can be added to today with one tap.
`/journal week` shows patterns and recommendations for the week ahead; it also arrives on Sunday at 20:00 if you
wrote anything that week. `/journal log` lists entries and `/journal delete <n>` removes one.

Entries are stored on your machine; their text is sent to Claude for replies and the weekly summary (`AI_USERS`
only). Messages that mention suicide or self-harm get crisis contacts straight away, without waiting for Claude. The
numbers are for the UK: change `CRISIS_TEXT` in `journal.py` if you are elsewhere. It is not a medical tool.

## Quick buttons

Four buttons stay under the message box:

| Button | What it does |
|---|---|
| ▶️ What now | Same as `/now` |
| 📅 Today | Same as `/today` |
| ➕ Add | Asks for a task; the next text or voice note (within 10 minutes) becomes one. “cancel” stops |
| 🆘 I'm stuck | One thing to do, with a 2-minute first step. ▶️ Start, or 🔀 Something else. Works without Claude |

A press is never read as a task, an answer or a journal entry, and questions that were open stay open.
People who joined earlier get the buttons after their next message or tap. `/start` brings them back.

## Nudges before each block

A few minutes before every timed block in today's plan you get a short reminder:

- **▶️ Start** shows one tiny first step (built-in rules in `nudges.py`, no Claude).
- **💤 Snooze 10 min** reminds you again.
- **❌ Skip** marks the block skipped, as in `/today`. ↩️ Undo takes it back.

`/nudges` shows the switches; `/nudges on`, `/nudges off` and `/nudges 10` (1–60 minutes, default 5) work too.
After your first plan the bot asks once if you want them. Until you choose, nudges follow your briefs: on if `/briefs`
is on, otherwise off. Marked blocks get no nudge. The tasks on a work list have no set time, so only the work block
itself gets one.

One job checks the saved plan every 30 seconds, so nudges survive a restart and follow a re-plan. If the bot was off
when a nudge was due, it still arrives as long as the block hasn't begun.

## Daily use

| Command | What it does |
|---|---|
| send text or a 🎙️ voice note | See *Voice first* above |
| `/today` | Today's plan. Tap a block to mark ✅ done · 🌓 partly · ❌ skipped |
| `/now` | What to do right now, and what's next |
| `/nudges` | Reminder before each block: on, off, how early |
| `/briefs on` | Morning, afternoon and evening check-ins, each with a short note from Claude |

The **morning brief** shows the day and one tiny first step. The **afternoon
brief** shows what's left and lets you tick things off. The **evening brief**
asks how each block went and previews tomorrow.

## Weekly use

| Command | What it does |
|---|---|
| `/plan` | Plans the next 7 days from now. `/plan next` plans next Monday–Sunday |
| `/review` | Rate each area and routine (worked / partly / didn't), add a text or voice reflection, and Claude suggests 3–5 changes. Suggestions that change a setting get an **Apply** button |
| `/coach <question>` | Ask Claude about your habits, routines or schedule; it sees your plan and recent progress |

Automatic: the review prompt arrives on Sunday at 18:00 (if briefs are on), and
next week's plan arrives on Sunday at 20:00. All times are in your own time zone
(zones that aren't on the full hour get the weekly plan at 20:30 or 20:45).

## How the week is planned

1. **Fixed blocks** come first: work hours, routines, and one-off `/event`s.
2. **Life areas** get their weekly hours as blocks in their preferred part of
   the day (morning / afternoon / evening / weekend / any). There are at most
   2 blocks of one area per day.
3. **Personal tasks** 🏠 get their own slot after work or at the weekend.
   **Side-project tasks** 🛠 are attached to side-project blocks.
4. **Work tasks** (deep, review, planning, calls, admin) are not given exact
   times. Each work day gets a short work list (filled to 70% of work hours),
   and you pick from it as you go.

A buffer (10 min by default) is kept after every block for transitions.
Re-planning in the middle of a day keeps whatever you've already marked or
started. Those blocks count towards the area's weekly hours, and a skipped task
moves to another day.

## Settings

| Command | Example |
|---|---|
| `/fixed` | `/fixed add weekdays 08:30 16:30 Work` · `/fixed add mon,wed 19:00 20:00 Football` · `/fixed del 2` |
| `/areas`, `/area` | `/area exercise hours 4` · `/area side block 60` · `/area partner when evening` · `/area add reading 2 📚 Reading` |
| `/briefs` | `/briefs morning 07:15` · `/briefs review sun 18:00` · `/briefs off` |
| `/set` | `/set day_start 07:00` · `/set day_end 23:00` · `/set buffer 10` |
| `/timezone` | `/timezone Lisbon` · `/timezone America/New_York` (nothing after it: shows the current one) |
| `/setup` | Shows all of the above |

## Task commands

`/list` (to do, then completed) · `/done <n> [n…]` · `/delete <n>` · `/clear` · `/priority <n> high|medium|low` ·
`/duration <n> <min>` · `/category <n> deep|review|planning|calls|admin|personal|side` ·
`/deadline <n> YYYY-MM-DD` · `/depends <n> <other>` · `/event <day> HH:MM HH:MM <title>` ·
`/events` · `/delevent <n>` · `/endweek`

## Claude

Coaching uses `claude-opus-5-5` through the `anthropic` SDK, with server-side
refusal fallback turned on. Credentials: run `ant auth login`, or set
`ANTHROPIC_API_KEY` in the service's environment file. If Claude can't be
reached, briefs and reviews still go out, without the coaching part.

## Configuration

| Env var | Default | Meaning |
|---|---|---|
| `BOT_TOKEN` | — | Telegram bot token (required) |
| `PLANNER_TZ` | `Europe/London` | Time zone for users who haven't picked their own with `/timezone` |
| `AI_USERS` | — | Comma-separated Telegram user IDs allowed to use Claude (briefs' notes, review, /coach). Nobody else can run up your bill |
| `AI_DAILY_LIMIT` | `25` | Max Claude coaching calls (briefs, review, /coach) per user per day |
| `AI_PARSE_DAILY_LIMIT` | `80` | Max voice notes/messages per user per day understood by Claude; after that, simple rules |
| `AI_JOURNAL_DAILY_LIMIT` | `20` | Max journal replies from Claude per user per day |
| `MAX_VOICE_SECONDS` | `180` | Longer voice notes are refused (no transcription) |
| `WHISPER_MODEL` | `small` | Voice transcription model (`base` is faster, `medium` more accurate) |

## Data storage

```
data/
  users.json             ← registered user IDs
  keyboards.json         ← users who already got the quick buttons
  nudges_<id>.json       ← nudges already sent and snoozes (today onwards)
  config_<id>.json       ← settings (life areas, fixed blocks, briefs under "life")
  tasks_<id>.json        ← tasks
  days_<id>.json         ← planned days with ✅/🌓/❌ status (last 70 days)
  reviews_<id>.json      ← weekly reviews and Claude's suggestions
  journal_<id>.json      ← journal entries
  journal_weeks_<id>.json ← weekly patterns and recommendations
  events_<id>.json       ← one-off events
  schedule_<id>.json     ← last plan's metadata (start, what didn't fit)
```

## Tests

```bash
.venv/bin/python -m pytest -q
```

---

## Roadmap

### Phase 1 — Critical Fixes ✅ Complete
Bugs and silent failures that affect reliability and data safety.

| # | Item | Status |
|---|---|---|
| 1.1 | Atomic file writes — prevent data corruption on crash | ✅ |
| 1.2 | Stale dependency cleanup — remove dead `depends_on` refs when task is deleted | ✅ |
| 1.3 | Schedule overflow warning — alert user when tasks don't fit the week | ✅ |
| 1.4 | `/list` length guard — split long task lists like schedule already does | ✅ |

### Phase 2 — Core Missing Features
Basic commands and UX that should exist.

| # | Item | Status |
|---|---|---|
| 2.1 | `/rename <number> <new title>` — edit a task's title | ⬜ |
| 2.2 | `/resetsetup` — re-trigger the onboarding wizard for existing users | ⬜ |
| 2.3 | `/stats` summary after `/endweek` — tasks done, hours completed, carried over | ⬜ |

### Phase 3 — Infrastructure
Reliability, security, and multi-user correctness.

| # | Item | Status |
|---|---|---|
| 3.1 | Bot token via environment variable — remove from source code | ✅ |
| 3.2 | Per-user Sunday notify time — respect each user's `sunday_notify_hour` config | ⬜ |
| 3.3 | Per-user time zone — `/timezone`, asked during setup | ✅ |

### Phase 4 — Future Ideas
Nice-to-have features for later consideration.

| # | Item |
|---|---|
| 4.1 | Deploy to Oracle Cloud Free Tier — always-on 24/7 without needing the laptop |
| 4.2 | Recurring tasks — tasks that auto-reappear each week |
| 4.3 | Task notes — add a description/context field to a task |

---

## Running continuously

The bot must be running for users to interact with it. Options:

**systemd (recommended for Linux laptops/desktops)**
Follow Quick Setup step 5. With `loginctl enable-linger` it starts at boot,
keeps running after you log out, and restarts on crash.

**Oracle Cloud Free Tier (always-on, free)**
Provision an Always Free Ampere A1 VM, clone the repo to `~/telegram-planner`,
then follow Quick Setup steps 3 and 5 on the VM. The bot then runs 24/7
independent of your laptop.
