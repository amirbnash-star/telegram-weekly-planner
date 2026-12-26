"""Understanding short spoken (or typed) replies without Claude.

Used for follow-up answers ("high", "about an hour", "Friday at 3"), simple
commands ("show my list", "plan my week") and as the fallback when Claude is
not available. All functions are pure; `today` is passed in.
"""

import re
from datetime import timedelta

PRIORITIES = ("high", "medium", "low")
CATEGORY_KEYS = ("deep", "review", "planning", "calls", "admin", "personal", "side")
PARTS = ("morning", "afternoon", "evening")
FIELDS = ("priority", "minutes", "category", "when")   # asked in this order

_WORDS = {w: n for n, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen twenty".split())}
_WORDS.update({"thirty": 30, "forty": 40, "forty-five": 45, "fifty": 50, "sixty": 60, "ninety": 90})

_DAYS = {"monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "tues": 1, "wednesday": 2, "wed": 2,
         "thursday": 3, "thu": 3, "thur": 3, "thurs": 3, "friday": 4, "fri": 4,
         "saturday": 5, "sat": 5, "sunday": 6, "sun": 6}
_DAY_RE = r"(monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tues?|wed|thur?s?|fri|sat|sun)"


def norm(text):
    """Lower case, digits for small number words, punctuation reduced to spaces."""
    t = re.sub(r"[–—]", "-", text.lower().replace("’", "'"))
    t = re.sub(r"\b(a|p)\.m\.?", r"\1m", t)           # Whisper writes "3 p.m."
    t = re.sub(r"[^\w:'.\- ]+", " ", t)
    t = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", t)         # keep 1.5 and 10.30, drop full stops
    t = re.sub(r"\b(" + "|".join(sorted(_WORDS, key=len, reverse=True)) + r")\b",
               lambda m: str(_WORDS[m.group(1)]), t)
    return re.sub(r"\s+", " ", t).strip()


# ─── single fields ───────────────────────────────────────────────────────────

_LOW_RE    = re.compile(r"\b(low|not (?:very |that |super |really )?(?:urgent|important)|no rush|"
                        r"whenever|someday|not a priority|can wait|nice to have)\b")
_HIGH_RE   = re.compile(r"\b(high|urgent|asap|a s a p|important|top|critical|crucial|top priority|"
                        r"really need|must do)\b")
_MEDIUM_RE = re.compile(r"\b(medium|normal|middle|mid|moderate|average|so so|regular)\b")


def parse_priority(text):
    t = norm(text)
    for level, rx in (("low", _LOW_RE), ("high", _HIGH_RE), ("medium", _MEDIUM_RE)):
        if rx.search(t):
            return level
    return None


def parse_minutes(text, bare=False):
    """Duration in minutes. bare=True also reads a lone number (≤8 → hours, else minutes)."""
    t = norm(text)
    if re.search(r"\bhalf (an|a) hour\b|\bhalf hour\b", t):
        return 30
    if re.search(r"\b(a )?quarter (of )?(an|a) hour\b", t):
        return 15
    if re.search(r"\b(an|a|1) hour and (a )?half\b|\b1 and (a )?half hours?\b|\bhour and a half\b", t):
        return 90
    if re.search(r"\b(a )?couple (of )?hours?\b", t):
        return 120
    if re.search(r"\b(a )?few hours\b", t):
        return 180
    m = re.search(r"\b(\d+(?:\.\d+)?) and (?:a )?half hours?\b", t)
    if m:
        return int(float(m.group(1)) * 60 + 30)
    m = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|h)\b(?:\s*(?:and\s*)?(\d+)\s*(?:minutes?|mins?|m)\b)?", t)
    if m:
        return int(float(m.group(1)) * 60) + int(m.group(2) or 0)
    if re.search(r"\b(an|a) hour\b|\bhour\b", t):
        return 60
    m = re.search(r"\b(\d+)\s*(?:minutes?|mins?|m)\b", t)
    if m:
        return int(m.group(1))
    if re.search(r"\b(quick|5 minutes?|tiny|two secs?)\b", t):
        return 15
    if bare:
        m = re.fullmatch(r"(?:about |around |maybe |like |roughly )?(\d+(?:\.\d+)?)(?: ish)?", t)
        if m:
            n = float(m.group(1))
            return int(n * 60) if n <= 8 else int(n)
    return None


_CATEGORY_RES = [
    ("side",     r"\bside(?: project| hustle| gig)?\b"),
    ("personal", r"\b(personal|home|house|household|life|errands?|private|chores?|shopping|myself|"
                 r"family|health|not work|non work)\b"),
    ("calls",    r"\b(calls?|phone|ring|meeting)\b"),
    ("admin",    r"\b(admin|emails?|paperwork|forms?|inbox)\b"),
    ("review",   r"\b(review|reviewing|check(?:ing)? over|proofread)\b"),
    ("planning", r"\b(planning|plan|organi[sz]e|organi[sz]ing)\b"),
    ("deep",     r"\b(deep|focus|focused|work|job|office|concentrat\w*)\b"),
]


def parse_category(text):
    t = norm(text)
    for key, rx in _CATEGORY_RES:
        if re.search(rx, t):
            return key
    return None


def guess_category(title):
    """A confident category from a task title alone, or None (then we ask)."""
    t = norm(title)
    if re.match(r"(call|phone|ring)\b", t):
        return "calls"
    if re.match(r"(email|e-mail|reply to|send an email)\b", t):
        return "admin"
    return None


def _next_weekday(today, wd, this=False):
    delta = (wd - today.weekday()) % 7
    if delta == 0 and not this:
        delta = 7
    return today + timedelta(days=delta)


_MONTHS = {m: n for n, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_MONTH = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|"
          r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?")
_NTH = r"(\d{1,2})(?:st|nd|rd|th)?\b"
# "5 January", "Tuesday the 5th of Jan", "January 5th 2027", with "on" or "by" in front.
# Not "2 may be late", "march 5 times" or "January 5-7".
_DATE_RE = re.compile(
    r"\b(?:(by|before|due(?: on| by)?|until|no later than)\s+|on\s+)?(?:(?:next |this )?" + _DAY_RE + r"\s+)?(?:the\s+)?(?:"
    + _NTH + r"\s+(?:of\s+)?" + _MONTH + r"(?!\s+(?:be|not|have|need|want)\b)|"
    + _MONTH + r"\s*(?:the\s+)?" + _NTH +
    r"(?!\s*(?:-|to\b|till?\b|until\b)\s*(?:the\s+)?\d|[:.]\d|\s*(?:am|pm|times|minutes?|mins?|hours?|hrs?|days?|weeks?)\b)"
    r")(?:\s+(20\d\d)\b)?", re.IGNORECASE)
_RANGE_BEFORE = re.compile(r"\d(?:st|nd|rd|th)?\s*(?:-|–|—|to|till?|until)\s*$", re.IGNORECASE)


def find_date(t, today):
    """The one calendar date in t: (start, end, date, is it a deadline). None if there is none.

    The date itself is None if it can't be one day: "5 to 12 January", two dates, 31 February.
    """
    found = list(_DATE_RE.finditer(t))
    if not found:
        return None
    m = found[0]
    by, _day, d1, month1, month2, d2, year = m.groups()
    day = None
    if len(found) == 1 and not _RANGE_BEFORE.search(t[:m.start()]):
        month = _MONTHS[(month1 or month2)[:3].lower()]
        for y in [int(year)] if year else range(today.year, today.year + 9):   # 9: the next 29 February
            try:
                d = today.replace(year=y, month=month, day=int(d1 or d2))
            except ValueError:
                continue
            if d >= today:
                day = d
                break
    return m.start(), m.end(), day, bool(by)


def _hour(h, m, ampm):
    h, m = int(h), int(m or 0)
    if ampm == "pm" and h < 12:
        h += 12
    elif ampm == "am" and h == 12:
        h = 0
    elif not ampm and 1 <= h <= 7:
        h += 12                       # "at 3" means 15:00 for a day planner
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return f"{h:02d}:{m:02d}"


def parse_when(text, today):
    """Day/time/part-of-day/deadline in a phrase. Returns a dict (maybe empty).

    Keys: day (date ISO), time (HH:MM), part (morning/afternoon/evening),
    deadline (date ISO), any (True if they said 'any time').
    """
    t = norm(text)
    out = {}
    if re.search(r"\b(any ?time|whenever|doesn't matter|does not matter|no preference|you (?:decide|choose|pick)|"
                 r"up to you|don't mind|flexible|any day)\b", t):
        out["any"] = True

    day = None
    if found := find_date(t, today):         # "5 January", "by January 31"
        start, end, date, is_deadline = found
        if not date:
            return out                       # guessing would put it on the wrong day
        t = t[:start] + " " + t[end:]
        if is_deadline:
            out["deadline"] = date.isoformat()
        else:
            day = date

    # deadline: "by friday", "before the 20th", "due tomorrow"
    dm = re.search(r"\b(?:by|before|due|until|no later than)\s+(?:the end of\s+)?(?:next\s+|this\s+)?"
                   r"(tomorrow|today|tonight|" + _DAY_RE + r"|the \d{1,2}(?:st|nd|rd|th)?|"
                   r"end of (?:the )?week|weekend)\b", t)
    if dm:
        out["deadline"] = _day_word(dm.group(1), today, this=True).isoformat()
        t = t[:dm.start()] + " " + t[dm.end():]

    if day:
        pass
    elif re.search(r"\bday after tomorrow\b", t):
        day = today + timedelta(days=2)
    elif re.search(r"\btomorrow\b", t):
        day = today + timedelta(days=1)
    elif re.search(r"\b(today|tonight|this (morning|afternoon|evening))\b", t):
        day = today
    elif m := re.search(r"\b(next )?weekend\b", t):
        day = _next_weekday(today, 5, this=True) if today.weekday() < 5 else today
        if m.group(1):
            day = _next_weekday(today, 5) + (timedelta(days=7) if today.weekday() >= 5 else timedelta())
    elif m := re.search(r"\bin (\d+) days?\b", t):
        day = today + timedelta(days=int(m.group(1)))
    elif m := re.search(r"\b(?:on |this |next |coming )?" + _DAY_RE + r"\b", t):
        day = _day_word(m.group(1), today)
    elif m := re.search(r"\bthe (\d{1,2})(?:st|nd|rd|th)\b", t):
        day = _day_word(m.group(0), today)
    if day:
        out["day"] = day.isoformat()

    tm = None
    if re.search(r"\b(noon|midday|lunch ?time)\b", t):
        tm = "12:00"
    elif m := re.search(r"\bhalf past (\d{1,2})\b", t):
        tm = _hour(m.group(1), 30, None)
    elif m := re.search(r"\b(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)\b", t):
        tm = _hour(m.group(1), m.group(2), m.group(3))
    elif m := re.search(r"\b(\d{1,2})[:.](\d{2})\b", t):
        tm = _hour(m.group(1), m.group(2), "am" if int(m.group(1)) >= 8 else None)
    elif m := re.search(r"\bat (\d{1,2})(?: o'?clock)?\b(?!\s*(?:minutes?|mins?|hours?|tasks?))", t):
        tm = _hour(m.group(1), 0, None)
    if tm:
        out["time"] = tm

    if re.search(r"\b(tonight|evening|after work|night)\b", t):
        out["part"] = "evening"
    elif re.search(r"\bafternoon\b", t):
        out["part"] = "afternoon"
    elif re.search(r"\bmorning\b", t):
        out["part"] = "morning"
    return out


def _day_word(word, today, this=False):
    word = word.strip()
    if word in ("today", "tonight"):
        return today
    if word == "tomorrow":
        return today + timedelta(days=1)
    if word in ("weekend", "end of week", "end of the week"):
        return _next_weekday(today, 4 if "end" in word else 6, this=True)
    if word in _DAYS:
        return _next_weekday(today, _DAYS[word], this=this)
    m = re.search(r"(\d{1,2})", word)
    n = int(m.group(1))
    month_day = today.replace(day=1)
    for _ in range(2):
        try:
            d = month_day.replace(day=n)
        except ValueError:
            d = None
        if d and d >= today:
            return d
        month_day = (month_day + timedelta(days=32)).replace(day=1)
    return today


# ─── whole replies ───────────────────────────────────────────────────────────

_YES = re.compile(r"^(yes|yeah|yep|yup|ya|sure|ok|okay|correct|right|do it|go ahead|confirm|please do|"
                  r"absolutely|definitely|that's right|yes please)\b")
_NO  = re.compile(r"^(no|nope|nah|cancel|stop|don't|never ?mind|forget it|leave it)\b")


def yes_no(text):
    t = norm(text)
    if _YES.match(t) and len(t.split()) <= 5:
        return True
    if _NO.match(t) and len(t.split()) <= 5:
        return False
    return None


def is_skip_all(text):
    t = norm(text)
    return bool(re.search(r"\b(skip (?:all|the rest|everything)|use (?:the )?defaults|defaults? for (?:all|the rest)|"
                          r"stop asking|that's (?:it|all|enough)|no more questions|just plan it)\b", t))


def is_skip(text):
    t = norm(text)
    return bool(re.fullmatch(r"(?:um |uh )?(skip|next|pass|default|don't know|dunno|not sure|no idea|"
                             r"whatever|skip (?:it|this|that)|next question)(?: please)?", t))


def parse_answer(text, field, today):
    """Everything a follow-up reply tells us. {} if nothing was understood.

    Several fields can come in one reply: "high, about an hour, tomorrow evening".
    """
    out = {}
    if p := parse_priority(text):
        out["priority"] = p
    if (m := parse_minutes(text, bare=(field == "minutes"))) and 5 <= m <= 12 * 60:
        out["minutes"] = m
    if (c := parse_category(text)) and not (c == "deep" and field != "category"):
        out["category"] = c
    w = parse_when(text, today)
    if w:
        out["when"] = w
    return out


# ─── commands ────────────────────────────────────────────────────────────────

_LEAD = r"(?:(?:ok|okay|so|hey|um|uh|right|please|can you|could you|would you|will you|i want to|i'd like to|let's|lets)\s+)*"
_COMMANDS = [
    ("plan_next", r"(?:plan|schedule|make a plan for) (?:my |the )?next week"),
    ("plan",      r"(?:re-?plan|plan|schedule|organi[sz]e|sort out) (?:my |the )?(?:week|schedule|plan|day)?(?: again)?|"
                  r"make (?:a |my )?(?:plan|schedule)|update (?:my |the )?plan"),
    ("list",      r"(?:show|see|read|give|send|what's|what is|what are|open)? ?(?:me )?(?:on )?(?:my |the )?"
                  r"(?:task list|to-?do list|todo list|list|tasks|to-?dos)"),
    ("today",     r"(?:show |what's |what is )?(?:on |planned )?(?:for )?(?:my )?(?:today|today's plan|my day|the day)"
                  r"(?: look like)?|what do i have today|what have i got today"),
    ("now",       r"what now|now|what(?:'s| is) next|what should i (?:do|be doing)(?: now| next)?|what do i do now"),
    ("review",    r"(?:start |do |weekly |my )*review(?: (?:my|the) week)?|weekly review"),
    ("help",      r"help|faq|how does this work|what can (?:i|you) (?:say|do)"),
    ("briefs_on", r"(?:turn |switch )?(?:on )?(?:the )?briefs? on|(?:turn|switch) on (?:the )?briefs?"),
    ("briefs_off", r"(?:turn |switch )?(?:off )?(?:the )?briefs? off|(?:turn|switch) off (?:the )?briefs?"),
]


def parse_command(text):
    """A whole-utterance command like 'show my list' → 'list', else None."""
    t = re.sub(r"[^\w' -]", " ", text.lower().replace("’", "'"))
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"\s+(please|thanks|thank you)$", "", t)
    for name, rx in _COMMANDS:
        if re.fullmatch(_LEAD + r"(?:" + rx + r")", t):
            return name
    return None


_UPDATE_RE = re.compile(
    r"^(?:please )?(?:make|set|change|move|put|mark|switch|push)\s+(?:task\s+|number\s+|no\s+)?(\d+)\s+(?:to\s+|as\s+|is\s+)?(.+)$")


def parse_update(text, today):
    """'make 3 high priority', 'move 4 to friday', 'task 2 takes two hours' → (number, fields) or None."""
    t = norm(text)
    m = _UPDATE_RE.match(t) or re.match(r"^(?:task|number)\s+(\d+)\s+(?:is|should be|takes|needs|to)?\s*(.+)$", t)
    if not m:
        return None
    fields = parse_answer(m.group(2), None, today)
    return (int(m.group(1)), fields) if fields else None


# ─── fallback: whole utterance → tasks (no Claude) ──────────────────────────

_DETAIL_RES = [
    r",?\s*(?:it's|its|it is|this is|that's)?\s*(?:really |very |super |quite )?"
    r"(?:urgent|asap|important|high priority|top priority|low priority|medium priority|not urgent|no rush)\b",
    r"\s*(?:for |takes? |about |around |roughly )*(?:half an hour|an hour and a half|a couple of hours|"
    r"\d+(?:\.\d+)? (?:hours?|minutes?|mins?|hrs?)|an hour|a few hours)\b",
    r"\s*(?:by|before|due|until)\s+(?:the end of\s+)?(?:next\s+|this\s+)?(?:tomorrow|today|tonight|" + _DAY_RE +
    r"|the \d{1,2}(?:st|nd|rd|th)?|end of (?:the )?week|weekend)\b",
    r"\s*(?:on |this |next |coming )?(?:the day after tomorrow|tomorrow|today|tonight|(?:next )?weekend|" + _DAY_RE +
    r"|in \d+ days?)(?:\s+(?:morning|afternoon|evening|night))?\b",
    r"\s*(?:in the |this )?(?:morning|afternoon|evening)\b",
    r"\s*(?:at |around |about )?(?:\d{1,2}(?:[:.]\d{2})?\s*(?:am|pm)|\d{1,2}:\d{2}|noon|midday|half past \d{1,2})\b",
    r"\s*\bat \d{1,2}(?: o'?clock)?\b",
    r"\s*\bon the \d{1,2}(?:st|nd|rd|th)\b",
    r"\s*\bafter work\b",
]


def _cut_date(t, today):
    """t without its calendar date, if it has a usable one."""
    found = find_date(t, today)
    return t[:found[0]] + " " + t[found[1]:] if found and found[2] else t


def _soft_norm(text):
    """Like norm() but keeps capitals, so titles read as spoken."""
    t = text.replace("’", "'")
    t = re.sub(r"\b(a|p)\.m\.?", r"\1m", t, flags=re.IGNORECASE)
    t = re.sub(r"\b(" + "|".join(sorted(_WORDS, key=len, reverse=True)) + r")\b",
               lambda m: str(_WORDS[m.group(1).lower()]), t, flags=re.IGNORECASE)
    return t


# "from 2 to 3", "2-3pm", "14:00 to 15:30": a start and an end time
_CLOCK = r"(\d{1,2})(?:[:.](\d{2}))?(?!\d)\s*(am|pm)?\b"
_RANGE_RE = re.compile(r"(?<![\w:.-])(from\s+)?" + _CLOCK + r"\s*(?:to|till?|until|-|–|—)\s*" + _CLOCK +
                       r"(?!\s*(?:hours?|hrs?|h|minutes?|mins?|days?|weeks?)\b)", re.IGNORECASE)
_AFTER_RANGE = re.compile(r"\s*(?:$|[,.;!?]|(?:on|at|in|with|this|next|coming|today|tonight|tomorrow|" + _DAY_RE +
                          r")\b)", re.IGNORECASE)
_REPEATS_RE = re.compile(r"\b(?:every|each|daily|weekdays|weekends)\b")


def _clock_options(h, m, ampm):
    """Every time of day (in minutes) that '2', '2pm' or '14:00' can mean."""
    hour, mins = int(h), int(m or 0)
    if mins > 59 or hour > (12 if ampm else 23) or (ampm and hour == 0):
        return []
    if ampm:
        return [(hour % 12 + (12 if ampm.lower() == "pm" else 0)) * 60 + mins]
    if hour == 12 or hour > 12 or h.startswith("0"):
        return [hour * 60 + mins]
    return [hour * 60 + mins, (hour + 12) * 60 + mins]


def _only_a_time(rest, today):
    """True if nothing names the appointment once its times are gone: "it's on Friday", but not "meeting Friday"."""
    title = extract_task(rest, today)[0].strip().lower()
    return len(title) < 3 or title in ("it's", "its", "it is", "that's", "this is")


def parse_range(text, today, day=None):
    """A start and end time on one day: (start HH:MM, end HH:MM, text without them), or None.

    Bare numbers ("from 2 to 3") only count with "from" and a day: "raise the price from 5 to 10" is
    not a time. `day` is the day of the task before, used if this is only a time ("Dentist on Friday, from 2 to 3").
    """
    t = re.sub(r"\b(?:noon|midday)\b", "12:00", _soft_norm(text), flags=re.IGNORECASE)
    m = _RANGE_RE.search(t)
    if not m:
        return None
    from_, h1, m1, ap1, h2, m2, ap2 = m.groups()
    rest = t[:m.start()] + " " + t[m.end():]
    plain = norm(rest)
    if _REPEATS_RE.search(plain) or len(re.findall(r"\b(?:today|tonight|tomorrow|" + _DAY_RE + r")\b", plain)) > 1:
        return None                                  # several days: one appointment would be wrong
    if (date := find_date(rest, today)) and not date[2]:
        return None                                  # "31 February": without a day it would land on today
    when = parse_when(rest, today)
    if "deadline" in when and "day" not in when:
        return None                                  # "by Friday" isn't the day of the appointment
    if not (ap1 or ap2 or ":" in m.group(0)):
        if not (from_ and (when.get("day") or (day and _only_a_time(rest, today))) and _AFTER_RANGE.match(t[m.end():])):
            return None

    starts, ends = _clock_options(h1, m1, ap1), _clock_options(h2, m2, ap2)
    if len(starts) == 2:
        if when.get("part") == "morning" and starts[0] >= 5 * 60:
            starts = starts[:1]
        elif when.get("part") in ("afternoon", "evening"):
            starts = starts[1:]
        elif len(ends) == 1 and (ap2 or int(h2) != 12):   # "11 to 1pm", "2 to 3pm": the closest start before the end
            starts = [s for s in starts if s < ends[0]][-1:]
        else:                                        # same guess as "at 3"
            starts = starts[1:] if 1 <= int(h1) <= 7 else starts[:1]
    ends = [e for e in ends if starts and e > starts[0]]
    if not ends:
        return None                                  # also "11pm to 1am": an event can't cross midnight
    return (*(f"{x // 60:02d}:{x % 60:02d}" for x in (starts[0], ends[0])), re.sub(r"\s+", " ", rest).strip(" ,.-"))


def extract_task(piece, today):
    """('Call the bank tomorrow at 10, urgent') → title 'Call the bank' + the details found."""
    details = parse_answer(piece, None, today)
    details.pop("category", None)
    if c := guess_category(piece):
        details["category"] = c
    title = piece
    if details:
        title = _cut_date(_soft_norm(piece), today)
        for rx in _DETAIL_RES:
            title = re.sub(rx, " ", title, flags=re.IGNORECASE)
        title = re.sub(r"\s+", " ", title).strip(" ,.-")
        title = re.sub(r"\b(and|then|it|it's|on|at|for|by)$", "", title, flags=re.IGNORECASE).strip(" ,.-")
    return title, details


def local_actions(text, today, split_fn):
    """Fallback without Claude: split into tasks and read details from each piece.

    A piece that is only details ("it's urgent", "tomorrow at 10") is merged
    into the task before it. A piece with a start and an end time is an appointment.
    """
    text = re.sub(r"\b" + _MONTH + r"(?=\s*\d)", lambda m: m.group(0).rstrip("."), text, flags=re.IGNORECASE)  # "Jan. 5"
    text = re.sub(r"\b(" + _MONTH + r"\s+" + _NTH + r"),(?=\s*20\d\d\b)", r"\1", text, flags=re.IGNORECASE)  # "January 5th, 2027"
    actions = []
    for piece in split_fn(text):
        last = actions[-1] if actions else {}
        if found := parse_range(piece, today, day=last.get("when", {}).get("day")):
            start, end, rest = found
            title, details = extract_task(rest, today)
            when = {k: v for k, v in details.get("when", {}).items() if k == "day"}
            if last.get("type") == "add_task" and _only_a_time(rest, today):   # "Dentist on Friday, from 2 to 3"
                when = {k: v for k, v in last.get("when", {}).items() if k == "day"} | when
                actions[-1] = {"type": "add_event", "title": last["title"],
                               "when": {**when, "time": start}, "end_time": end}
                continue
            if len(title) >= 3:
                actions.append({"type": "add_event", "title": title[0].upper() + title[1:],
                                "when": {**when, "time": start}, "end_time": end})
                continue
        if actions and looks_like_answer(piece):         # "it's personal", "about an hour"
            details = parse_answer(piece, "category", today)
            title = ""
        else:
            title, details = extract_task(piece, today)
        if len(title) < 3 or title.lower() in ("it", "its", "this", "that"):
            if actions:
                for k, v in details.items():
                    if k == "when":
                        actions[-1]["when"] = {**actions[-1].get("when", {}), **v}
                    else:
                        actions[-1].setdefault(k, v)
            continue
        actions.append({"type": "add_task", "title": title[0].upper() + title[1:], **details})
    return actions


# ─── checking Claude's actions ───────────────────────────────────────────────

ACTION_TYPES = {"add_task", "add_event", "complete", "delete", "update", "command", "question", "journal", "unclear"}
COMMANDS = {"list", "today", "now", "plan", "plan_next", "review", "briefs_on", "briefs_off", "help"}
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _valid_date(s, today):
    from datetime import date
    try:
        d = date.fromisoformat(str(s))
    except ValueError:
        return None
    return d.isoformat() if today - timedelta(days=1) <= d <= today + timedelta(days=366) else None


def clean_ai_actions(raw, n_tasks, today):
    """Keep only well-formed actions, in the same shape local_actions() makes."""
    out = []
    for a in (raw or [])[:12]:
        if not isinstance(a, dict) or a.get("type") not in ACTION_TYPES:
            continue
        typ = a["type"]
        act = {"type": typ}
        if title := str(a.get("title") or "").strip()[:200]:
            act["title"] = title
        nums = [n for n in (a.get("numbers") or []) if isinstance(n, int) and 1 <= n <= n_tasks]
        if nums:
            act["numbers"] = list(dict.fromkeys(nums))
        if a.get("priority") in PRIORITIES:
            act["priority"] = a["priority"]
        if isinstance(a.get("minutes"), int) and 5 <= a["minutes"] <= 12 * 60:
            act["minutes"] = a["minutes"]
        if a.get("category") in CATEGORY_KEYS:
            act["category"] = a["category"]
        when = {}
        if d := _valid_date(a.get("day"), today):
            when["day"] = d
        if _TIME_RE.match(str(a.get("time") or "")):
            when["time"] = a["time"]
        if a.get("part") in PARTS:
            when["part"] = a["part"]
        if d := _valid_date(a.get("deadline"), today):
            when["deadline"] = d
        if when:
            act["when"] = when
        if _TIME_RE.match(str(a.get("end_time") or "")):
            act["end_time"] = a["end_time"]
        if a.get("command") in COMMANDS:
            act["command"] = a["command"]
        if q := str(a.get("question") or "").strip()[:500]:
            act["question"] = q

        if typ == "add_event" and not (title and when.get("time")):
            act["type"] = typ = "add_task"          # no start time: it's a task
        if typ in ("add_task", "add_event") and not title:
            continue
        if typ in ("complete", "delete", "update") and not nums:
            continue
        if (typ == "command" and "command" not in act) or (typ == "question" and "question" not in act):
            continue
        out.append(act)
    return out


_ANSWER_WORDS = set("""
high medium low urgent important priority not very really super quite normal top asap no rush
personal work side project call calls phone ring email emails admin deep focus focused review planning
home errand errands chores family health meeting paperwork
it it's its is be should probably maybe i think about around roughly like um uh er ok okay so yeah
let's lets say make do the a an for takes take will would just please any time anytime whenever day
week this next on at in by of minutes minute mins hours hour hrs half quarter and or ish thanks thank
you m h am pm o'clock oclock guess reckon mean my job office myself quick quickly kind sort that that's
one task fine prefer rather want wanna to need needs should could can me go let put set gonna going
sometime some point days night tonight today tomorrow weekend evening morning afternoon after before
lunch noon midday early late later first thing hmm erm well right
""".split())


def looks_like_answer(text):
    """True if nothing is left after removing dates, times, lengths and answer words."""
    t = _DATE_RE.sub(" ", _soft_norm(text).lower())
    for rx in [*_DETAIL_RES, r"\bthe \d{1,2}(?:st|nd|rd|th)\b"]:
        t = re.sub(rx, " ", t, flags=re.IGNORECASE)
    words = [w for w in re.findall(r"[a-z']+|\d+", t) if w not in _ANSWER_WORDS and w not in _DAYS]
    return not words
