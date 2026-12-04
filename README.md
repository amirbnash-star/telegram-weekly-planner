# Telegram Weekly Planner Bot

A personal Telegram bot that manages your tasks and generates a smart weekly
schedule based on your personal work template. Multi-user — everyone who starts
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
pip install "python-telegram-bot[job-queue]>=22.0"
```

### 4 — Run the bot

```bash
python3 bot.py
```

### 5 — Auto-start on boot (Linux)

```bash
# Install the systemd user service
cp telegram-planner.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable telegram-planner
systemctl --user start telegram-planner
```

Service logs: `journalctl --user -u telegram-planner -f`

---

## Inviting others

Share your bot's Telegram link: `t.me/YourBotUsername`

Anyone who opens it and sends `/start` gets their own **completely private**
task list, schedule, and config. Data is stored separately per user in the
`data/` folder keyed by Telegram user ID.

---

## Onboarding

New users are walked through a setup wizard on first `/start`:

1. **Work days** — tap to toggle each day on/off
2. **Start hour** — type e.g. `6` for 6:00 AM
3. **End hour** — type e.g. `2` for 2:00 AM (active hours calculated automatically)
4. **Work block** — type in minutes e.g. `150` for 2.5 h
5. **Break length** — type in minutes e.g. `30`
6. **Sleep hours** — type e.g. `4`

Returning users skip onboarding and go straight to the help message.

---

## Commands

| Command | Description |
|---|---|
| `/list` | View all your tasks with priority, category, and duration |
| `/schedule` | Generate and preview next week's plan |
| `/setup` | View your current weekly template |
| `/set <key> <value>` | Change a template setting (see below) |
| `/priority <number> <level>` | Change task priority — `high`, `medium`, `low` |
| `/duration <number> <minutes>` | Change task duration in minutes |
| `/category <number> <type>` | Change task category (see below) |
| `/done <number>` | Mark a task as complete |
| `/delete <number>` | Remove a task |
| `/clear` | Remove all completed tasks |

**Adding tasks:** just send any message — the bot will ask for priority,
duration, and category via inline buttons.

---

## Task fields

### Priority
| Level | Emoji | Meaning |
|---|---|---|
| `high` | 🔴 | Scheduled first — highest energy blocks |
| `medium` | 🟡 | Default |
| `low` | 🟢 | Scheduled last |

### Category
| Category | Emoji | Cognitive weight |
|---|---|---|
| `deep` | 💼 | Heavy — deep focused work |
| `review` | 📋 | Heavy — reading, reviewing, feedback |
| `planning` | 🗂️ | Medium — planning, organising |
| `calls` | 📞 | Light — meetings, calls |
| `admin` | 📧 | Light — emails, quick responses |

### Duration
Set in minutes via inline button (30 / 60 / 120 / 180) or any value with:
```
/duration 2 45
```

---

## Schedule logic

Tasks are distributed across your configured work days, then ordered within
each day using smart scheduling:

1. **Priority sort** — high priority tasks land on the first work day
2. **Category batching** — same-category tasks grouped into the same block
   (all emails together, all deep work together)
3. **Cognitive flow** — pattern: 2 heavy blocks → 1 light block → repeat,
   so focus and recovery alternate naturally through the day
4. **Full 24 h view** — work blocks 💼 + breaks ☕ + sleep 😴

If the schedule is too long for one message (many days / short blocks),
it is automatically split into one message per day.

Every **Sunday at 8 PM** the schedule is sent automatically to every
registered user based on their own template.

---

## Template settings

View with `/setup`. Change any setting with `/set`:

| Key | Description | Example |
|---|---|---|
| `days` | Work days (comma-separated) | `/set days tue,wed,thu` |
| `work_start` | Start hour (0–23) | `/set work_start 6` |
| `active` | Active hours per day (work + breaks) | `/set active 20` |
| `block` | Work block length in minutes | `/set block 150` |
| `break` | Break length in minutes | `/set break 30` |
| `sleep` | Sleep hours appended after active window | `/set sleep 4` |

---

## Data storage

All user data lives in the `data/` folder:

```
data/
  users.json               ← list of all registered user IDs
  tasks_<user_id>.json     ← task list per user
  schedule_<user_id>.json  ← last generated schedule per user
  config_<user_id>.json    ← personal template per user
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

### Phase 4 — Future Ideas
Nice-to-have features for later consideration.

| # | Item |
|---|---|
| 4.1 | Deploy to Oracle Cloud Free Tier — always-on 24/7 without needing the laptop |
| 4.2 | Recurring tasks — tasks that auto-reappear each week |
| 4.3 | Task notes — add a description/context field to a task |
| 4.4 | Time zone support — per-user timezone for accurate scheduling |

---

## Running continuously

The bot must be running for users to interact with it. Options:

**systemd (recommended for Linux laptops/desktops)**
```bash
systemctl --user enable telegram-planner
systemctl --user start telegram-planner
```
Auto-starts on login and restarts on crash.

**Oracle Cloud Free Tier (always-on, free)**
Provision an Always Free Ampere A1 VM, copy files via `scp`, install
dependencies, and set up a systemd system service. The bot then runs 24/7
independent of your laptop.

See setup steps in conversation history or Oracle Cloud docs.
