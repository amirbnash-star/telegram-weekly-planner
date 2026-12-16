"""In-app FAQ: one topic per page, opened from a button menu (/faq or /help)."""

# (key, button label, page text in Telegram HTML). Keep each page under ~3500 chars.
TOPICS = [
    ("voice", "🎙️ Just talk", """<b>🎙️ Just talk</b>
Hold 🎙️ and say it the way you'd tell a friend. Typing works the same way.

<b>Add &amp; plan</b>
“Call the plumber tomorrow at 9, it's urgent, and book a haircut Saturday afternoon”
→ 2 tasks, with what you said already filled in.
Then I ask only what's missing, one question at a time:
priority → how long → what kind → when.
Answer by voice (“high”, “about 45 minutes”, “personal”, “Friday evening”), by typing, or tap a button.
Several at once works: “low, half an hour, any time”.
“skip” skips a question · “just plan it” stops the questions and uses defaults.
When the questions are done I re-plan your week and tell you where each task went.

<b>Appointments</b>  “Dentist on Friday from 2 to 3” → pinned in your plan.

<b>Finish or remove</b>
“done 2 and 5” · “I called the bank” · “delete 3”
I show which tasks I mean, then you say “yes” or “no”.

<b>Change</b>
“make 3 high priority” · “move 4 to Friday” · “task 2 takes two hours”

<b>Look</b>
“show my list” · “what's on today” · “what now” · “plan my week” · “plan next week” · “weekly review” · “turn on briefs”

<b>Ask</b>  “how do I stop skipping the gym?” → Claude answers.

<b>Oops?</b> Tap ↩️ Undo under what I added.

<i>“at 3” means 3 pm. If you don't say what kind of task it is, it's personal and gets its own time slot; say “work” to put it on a day's work list. Longer notes are understood by Claude (80 a day); short ones are understood on this machine.</i>"""),

    ("tasks", "➕ Adding tasks", """<b>➕ Adding tasks</b>

<b>Say it:</b> hold 🎙️ and talk. One note can hold several tasks, with details:
“call the bank tomorrow at 10, email the landlord and finish the report by Thursday” → 3 tasks.
<b>Type it:</b> send the same as a message.
Tap ↩️ <b>Undo</b> if I got it wrong.

Then I ask only what you didn't say (answer by voice, typing or a button):
1. <b>Priority</b> 🔴 high · 🟡 medium · 🟢 low
2. <b>How long</b> 15 min … 3 h, or say any length
3. <b>Type</b> — this decides <i>where</i> it goes in your week:
   💼 Deep · 📋 Review · 🗂️ Planning · 📞 Calls · 📧 Admin → your <b>work list</b> during work hours
   🏠 Personal → its own slot after work or at the weekend
   🛠 Side project → attached to your side-project time
4. <b>When</b> — a day, a day and time (“Friday at 3”), a part of the day, or “any time”

Then the week is re-planned and I tell you where each task went.
More things to say: <b>🎙️ Just talk</b>.
Tip: start voice notes with the action — “call…”, “book…”, “finish…”.
Finished tasks? Say <i>“done 2 and 5”</i> — see <b>✏️ Change / remove tasks</b>."""),

    ("edit", "✏️ Change / remove tasks", """<b>✏️ Changing and removing tasks</b>

First send /list — every task has a <b>number</b>. Use that number below.

<b>Finish:</b> 🎙️ say <i>“done 2 and 5”</i>, <i>“I finished three and seven”</i> or <i>“tick off 4”</i>
  — or type the same, or <code>/done 2 5</code>, or tick it in /today.
  You'll see the task names to confirm. Finished tasks move to <b>✅ Completed</b> in /list and come off your schedule.
<b>Delete:</b> <code>/delete 3</code>
<b>Clear all finished:</b> /clear
<b>Rename:</b> delete it and add it again

<b>Change details</b>
<code>/priority 3 high</code>  — high · medium · low
<code>/duration 3 45</code>  — minutes
<code>/category 3 personal</code>  — deep · review · planning · calls · admin · personal · side
<code>/deadline 3 2026-12-20</code>  — or <code>/deadline 3 clear</code>
<code>/depends 4 3</code>  — do task 4 only after task 3
<code>/undepends 4 3</code>  — remove that link

<b>One-off appointments</b> (blocked out of your plan)
<code>/event fri 14:00 15:00 Doctor</code>  — day name or <code>2026-12-20</code>
/events — list them · <code>/delevent 2</code> — remove #2

After changing things, send /plan to rebuild the week."""),

    ("day", "☀️ Your day", """<b>☀️ Your day</b>

/today — today's plan. <b>Tap a block</b> to cycle:
⬜ → ✅ done → 🌓 partly → ❌ skipped → ⬜
Work-list tasks under 💼 Work tick off the task itself.

/now — what to do <b>right now</b> and what's next (and when).
During work hours it suggests 3 tasks from today's work list.

<b>Why marking matters:</b> your ✅/🌓/❌ marks feed the weekly review, so Claude can spot patterns (e.g. “exercise after work gets skipped every time”).

Missed a block? No guilt — mark it ❌ and move on. If the day fell apart, send /plan: it re-plans from <i>now</i> and keeps what you already marked."""),

    ("journal", "📔 ADHD journal", """<b>📔 ADHD journal</b>
A private place to say how it's going, above all when you're stuck.

<b>Write or talk</b>
Send /journal, then a voice note. Or start with the word: 🎙️ “<b>Journal:</b> I sat down to work and two hours vanished”.
Saying how you feel works on its own too: “I'm overwhelmed and can't start anything”.

<b>What you get back</b>
A short reply fitted to that moment, and often one tiny next step. Tap ➕ to put the step in today's plan.

<b>Learn your patterns</b>
<code>/journal week</code> — what came up this week, what helped, and what to do in the week ahead. It also arrives <b>Sunday at 20:00</b> if you wrote anything that week. Your weekly /review uses your entries too.
<code>/journal log</code> — your last 7 entries

<b>Remove</b>
🗑 under the reply, or <code>/journal delete 3</code>

<b>Privacy</b>
Voice notes are turned into text on the computer running this bot, and entries are stored there. The text is sent to Claude to write replies (up to 20 a day) and the weekly summary.

<i>This is a thinking aid. It can't diagnose ADHD or advise on medication. If you're in crisis: 999 in danger, Samaritans 116 123, NHS 111.</i>"""),

    ("briefs", "🔔 Daily briefs", """<b>🔔 Daily briefs</b>

Three check-ins a day, each ending with a short note from Claude:
☀️ <b>Morning</b> — today's plan + one tiny first step
🌤 <b>Afternoon</b> — what's left + tap what's done so far
🌙 <b>Evening</b> — mark how each block went + tomorrow's preview

<b>Turn on / off</b>
<code>/briefs on</code> · <code>/briefs off</code>

<b>Change the times</b>
<code>/briefs morning 07:15</code>
<code>/briefs afternoon 13:30</code>
<code>/briefs evening 21:00</code>

<b>Change when the weekly review arrives</b>
<code>/briefs review sun 18:00</code>

Send /briefs on its own to see your current times."""),

    ("nudges", "⏰ Nudges & buttons", """<b>⏰ Nudges &amp; quick buttons</b>

<b>Nudges</b>: a short reminder 5 minutes before each block in today's plan.
▶️ <b>Start</b> — shows one tiny first step
💤 <b>Snooze</b> — reminds you again in 10 minutes
❌ <b>Skip</b> — marks the block skipped (↩️ Undo if you slipped)

/nudges — on, off and how early, with buttons
<code>/nudges on</code> · <code>/nudges off</code> · <code>/nudges 10</code>
Until you choose, nudges follow your briefs: on if /briefs is on.
Blocks you already marked stay quiet. So do work-list tasks, as they have no set time.

<b>Buttons under the message box</b>
▶️ <b>What now</b> — same as /now
📅 <b>Today</b> — same as /today
➕ <b>Add</b> — then type or say the task (“cancel” to stop)
🆘 <b>I'm stuck</b> — one thing and one 2-minute step. Tap 🔀 for something else.

Buttons gone? Send /start."""),

    ("week", "🗓️ Planning the week", """<b>🗓️ Planning the week</b>

/plan — plans the next 7 days from now
<code>/plan next</code> — plans next Monday → Sunday
Every <b>Sunday at 20:00</b> next week's plan arrives automatically.

<b>How the plan is built</b>
1. 📌 <b>Fixed blocks</b> first: work hours, routines, /event appointments
2. 🎯 <b>Life areas</b> get their weekly hours, in their preferred time of day (max 2 blocks of one area per day)
3. 🏠 Personal tasks get a slot; 🛠 side-project tasks ride on side-project time
4. 💼 Work tasks go on each work day's <b>work list</b> (filled to ~70% of work hours) — no exact times, you pick on demand

A <b>buffer</b> (10 min) is kept after every block for switching.

<b>“Didn't fit” warning?</b> Lower some /areas hours, shorten tasks, or free up time in /fixed.
Re-run /plan any time — it keeps what you already ticked today."""),

    ("areas", "🎯 Life areas", """<b>🎯 Life areas</b> (weekly time targets)

Defaults: ❤️ partner time <code>partner</code> · 👨‍👩‍👧 family <code>family</code> · 🏃 exercise <code>exercise</code> · 🛠 side project <code>side</code> · 🛋 down time <code>downtime</code>
/areas — see yours. The word in <code>code</code> is the area's <b>key</b>.

<b>Change an area</b>
<code>/area exercise hours 4</code>  — hours per week
<code>/area side block 60</code>  — minutes per session (15–240)
<code>/area partner when evening</code>  — morning · afternoon · evening · weekend · any

<b>Add an area</b>
<code>/area add reading 2 📚 Reading</code>
= key, hours/week, emoji, name. New areas start as 60-min blocks, any time — change with the commands above.

<b>Remove an area</b>
<code>/area del reading</code>
To pause one without deleting: <code>/area reading hours 0</code>

Time windows: morning before 12:00 · afternoon 12–18 · evening after 18:00 · weekend Sat/Sun 10–20 · any = whenever free.
Then send /plan."""),

    ("fixed", "📌 Work hours & routines", """<b>📌 Work hours &amp; routines</b> (fixed blocks)

Fixed blocks happen at the same time every week; everything else is planned around them.
/fixed — see the list with <b>numbers</b>.

<b>Add</b>
<code>/fixed add weekdays 08:30 16:30 Work</code>
<code>/fixed add mon,wed 19:00 20:00 Football</code>
<code>/fixed add daily 07:00 07:30 Morning routine</code>
Days: <code>daily</code> · <code>weekdays</code> · <code>weekend</code> · <code>mon-fri</code> · <code>tue,thu</code>
A block whose name starts with “Work” becomes your work hours (where the work list goes).

<b>Remove</b>
<code>/fixed del 2</code>

<b>Change</b> (e.g. new work hours)
remove it, then add it again:
<code>/fixed del 2</code>
<code>/fixed add weekdays 09:00 17:00 Work</code>

Different hours on Fridays? Add two blocks: <code>mon-thu</code> and <code>fri</code>.
Then send /plan."""),

    ("review", "🧭 Weekly review & Claude", """<b>🧭 Weekly review &amp; Claude</b>

/review — or it arrives Sunday 18:00 when briefs are on.
1. For each area and routine tap ✅ worked · 🌓 partly · ❌ didn't (numbers = blocks done/planned)
2. Tap <b>Next</b>, then send a text <b>or voice note</b> on what got in the way — or Skip
3. Claude looks at your marks, ratings, notes and past reviews and sends a summary, wins and 3–5 suggestions
4. Suggestions that change a setting have an <b>Apply</b> button (e.g. “Exercise → morning”). Tap to apply, then <b>📅 Plan next week</b>

<b>Ask Claude anything</b>
<code>/coach I keep skipping exercise, what should I change?</code>
<code>/coach how do I stop doom-scrolling at night?</code>
Claude sees your plan, settings, recent progress and last review.

Undo an applied suggestion by changing it back with /area.
/endweek — the older tick-off list for tasks (marks them done, shows what carries over)."""),

    ("settings", "⚙️ Settings", """<b>⚙️ Settings</b>

/setup — everything on one screen.

<b>Your day</b>
<code>/set day_start 07:00</code> — nothing is planned before this
<code>/set day_end 23:00</code> — nothing is planned after this
<code>/set buffer 10</code> — minutes kept free after each block (0–60)

<b>Where you are</b>
<code>/timezone Lisbon</code> — plans, briefs and “tomorrow” follow your clock. /timezone shows the current one. Travelling? Change it, then /plan.

<b>Elsewhere</b>
Work hours &amp; routines → /fixed
Life areas &amp; targets → /areas
Brief times, review day → /briefs

<b>Starting over with work hours?</b> Use /fixed (delete Work, add it again).
All changes apply the next time you /plan."""),

    ("trouble", "🛟 Troubleshooting", """<b>🛟 Troubleshooting</b>

<b>Voice note not understood?</b> Speak a bit slower, start with the action, or type it. Long notes take a few seconds.
<b>Tasks missing from the plan?</b> Check the “Didn't fit” list after /plan. Work tasks are on the work list under 💼 Work, not as time blocks.
<b>Plan looks too full?</b> Lower /areas hours, raise <code>/set buffer</code>, or remove a /fixed block. Empty space is good for ADHD.
<b>No coaching note in briefs?</b> Claude couldn't be reached, or the daily limit (25 Claude replies) is used up. The brief still came.
<b>Voice note refused?</b> Max 3 minutes per note — split long ones.
<b>Buttons say “expired”?</b> Send the command again (e.g. /review).
<b>Briefs not arriving?</b> <code>/briefs on</code>, and check the times with /briefs. Wrong hour? /timezone.

Commands menu: tap the <b>/</b> or ☰ Menu button next to the message box.
This FAQ: /faq or /help any time."""),
]

_BY_KEY = {k: (label, text) for k, label, text in TOPICS}

INTRO = ("❓ <b>FAQ — how to use, add, change and remove things</b>\n\n"
         "Pick a topic. Every page shows the exact commands to copy.\n"
         "What is kept about you, and where it goes: /privacy")


def privacy(claude_on):
    """The /privacy notice. It differs only in whether this person's words can go to Claude."""
    if claude_on:
        claude = ("<b>Claude is on for your account.</b> To write replies, these go to Claude, an AI made by "
                  "Anthropic: longer messages and voice notes (as text), journal entries, your /review answers, "
                  "/coach questions, and for check-ins and reviews the parts of your plan and recent progress "
                  "they need. Anthropic's policy: https://www.anthropic.com/legal/privacy")
    else:
        claude = ("<b>Claude is off for your account</b>, so nothing you send goes to Claude. "
                  "Everything is understood on the computer that runs this bot.")
    return ("🔒 <b>Your data</b>\n\n"
            "<b>What is kept:</b> your tasks, plan, events, settings, check-in marks, reviews and journal entries. "
            "They are saved as files on the computer that runs this bot, and whoever runs it can read them.\n\n"
            "<b>Voice notes</b> are turned into text on that computer. The recording is deleted straight after.\n\n"
            f"{claude}\n\n"
            "Your messages also pass through Telegram, like any chat: https://telegram.org/privacy\n\n"
            "<b>Remove things:</b> <code>/delete n</code> or <code>/clear</code> for tasks, "
            "<code>/delevent n</code> for events, <code>/journal delete n</code> or 🗑 for journal entries. "
            "To have everything removed, ask the person who runs this bot.")


def menu_rows(button_cls):
    rows, row = [], []
    for k, label, _ in TOPICS:
        row.append(button_cls(label, callback_data=f"faq:{k}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return rows


def page(key):
    return _BY_KEY.get(key, (None, None))[1]


def find(word):
    """Map a word after /faq (e.g. 'areas', 'voice') to a topic key."""
    word = word.lower()
    aliases = {"diary": "journal", "feelings": "journal", "talk": "voice", "say": "voice", "speak": "voice", "add": "tasks", "remove": "edit", "delete": "edit", "change": "edit",
               "today": "day", "now": "day", "plan": "week", "work": "fixed", "routine": "fixed",
               "routines": "fixed", "claude": "review", "coach": "review", "set": "settings", "nudge": "nudges", "buttons": "nudges", "keyboard": "nudges", "stuck": "nudges", "help": "trouble"}
    if word in _BY_KEY:
        return word
    return aliases.get(word)
