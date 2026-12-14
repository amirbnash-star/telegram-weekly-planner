"""ADHD journal: the parts that need neither Telegram nor Claude.

An entry is {id, at, text, energy, focus, mood, struggles, helped, next_step, minutes, reply}.
Scores are 1-5, or 0 when the person gave no sign of it.
"""

import re
from collections import Counter
from datetime import date, timedelta

MAX_CHARS = 4000
MODE_MINUTES = 15        # how long "/journal" keeps waiting for the entry

STRUGGLES = {
    "starting":     "getting started",
    "focus":        "staying focused",
    "overwhelm":    "overwhelm",
    "time":         "losing track of time",
    "forgetting":   "forgetting things",
    "emotions":     "big emotions",
    "impulsivity":  "impulsive choices",
    "hyperfocus":   "getting stuck in hyperfocus",
    "switching":    "switching tasks",
    "sleep":        "sleep",
    "restlessness": "restlessness",
    "people":       "people and conflict",
    "decisions":    "making decisions",
}

# ─── is this a journal entry? ────────────────────────────────────────────────

_PREFIX = re.compile(
    r"^\W*(?:(?:dear\s+)?(?:diary|journal)(?:\s+(?:entry|this|that))?"
    r"|(?:add|save|put|note)\s+(?:this\s+)?(?:to|in)\s+(?:my\s+)?(?:journal|diary))\b(?!\s+(?:app|bot|article|club|paper))[\s,.:;!–—-]*",
    re.I)

_FEELING = re.compile(
    r"^\W*(?:(?:honestly|ugh|right|so|okay|ok|well|today|right now|at the moment|just)[\s,]+)*(?:"
    r"(?:i\s*(?:'|’)?\s*(?:a)?m|i\s+(?:just\s+)?(?:feel|felt|have been|was|keep)|i(?:'|’)ve been|feeling)\s+"
    r"(?:(?:feeling|so|really|very|too|a bit|a little|completely|totally|just|getting|quite|pretty)\s+)*"
    r"(?:overwhelmed|anxious|stressed|struggling|stuck|exhausted|drained|tired|burnt out|burned out|low|sad|angry|"
    r"frustrated|restless|distracted|scattered|paralysed|paralyzed|ashamed|guilty|useless|lonely|numb|flat|"
    r"irritable|panicking|procrastinating|spiralling|spiraling|unmotivated|foggy|wired|hopeless|awful|terrible|rubbish)\b"
    r"|i\s+(?:just\s+)?(?:can(?:'|’)?t|cannot|couldn(?:'|’)?t)\s+(?:seem to\s+)?(?:focus|concentrate|start|get started|get going|cope|think straight|stop scrolling|sleep)\b)",
    re.I)


def strip_prefix(text):
    """'Journal: today was hard' → 'today was hard'. None when there's no such opening."""
    m = _PREFIX.match(text or "")
    return text[m.end():].strip() if m else None


def sounds_like_feeling(text):
    return bool(_FEELING.match(text or ""))


# ─── safety ──────────────────────────────────────────────────────────────────

_CRISIS = re.compile(
    r"\b(?:suicid\w*|kill(?:ing)?\s+myself|end(?:ing)?\s+(?:my\s+life|it\s+all)|take\s+my\s+own\s+life|self[\s-]?harm\w*|"
    r"(?:hurt|hurting|harm|harming|cut|cutting)\s+myself|"
    r"(?:want|wanted|wish)\s+(?:to\s+die|i\s+(?:was|were)\s+dead)|don(?:'|’)?t\s+want\s+to\s+(?:be\s+here|live|be\s+alive|exist)|"
    r"no\s+(?:reason|point)\s+(?:to|in)\s+(?:live|living)|better\s+off\s+(?:dead|without\s+me))\b", re.I)

CRISIS_TEXT = (
    "💛 I'm really glad you said that. You don't have to handle it on your own, and a person can help more than I can.\n\n"
    "<b>In danger right now, or you've hurt yourself?</b> Call <b>999</b> or go to A&amp;E.\n"
    "<b>Need to talk to someone now?</b> Samaritans, free, day and night: <b>116 123</b>.\n"
    "<b>Urgent mental health help (UK):</b> NHS <b>111</b>, then choose the mental health option.\n"
    "<b>Rather text?</b> Send <b>SHOUT</b> to <b>85258</b>.\n\n"
    "If you can, tell one person near you how you're feeling. Not in the UK? Use your local emergency number.")


def is_crisis(text):
    return bool(_CRISIS.search(text or ""))


# ─── entries ─────────────────────────────────────────────────────────────────

def _score(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 5 else 0


def new_entry(entries, text, now, ai=None):
    """Build the next entry. `ai` is Claude's reading of it, or None."""
    ai = ai or {}
    minutes = ai.get("minutes")
    return {
        "id": max((e["id"] for e in entries), default=0) + 1,
        "at": now.strftime("%Y-%m-%dT%H:%M"),
        "text": text[:MAX_CHARS],
        "mood": _score(ai.get("mood")), "energy": _score(ai.get("energy")), "focus": _score(ai.get("focus")),
        "struggles": [s for s in dict.fromkeys(ai.get("struggles") or []) if s in STRUGGLES],
        "helped": (ai.get("helped") or "").strip()[:200],
        "next_step": (ai.get("next_step") or "").strip()[:120],
        "minutes": min(240, max(5, minutes)) if isinstance(minutes, int) and minutes > 0 else 0,
        "reply": (ai.get("reply") or "").strip(),
    }


def between(entries, start, end):
    """Entries from date `start` up to and including date `end`."""
    return [e for e in entries if start.isoformat() <= e["at"][:10] <= end.isoformat()]


def last_days(entries, today, days=7):
    return between(entries, today - timedelta(days=days - 1), today)


def day_part(at):
    h = int(at[11:13])
    return "morning" if 5 <= h < 12 else "afternoon" if 12 <= h < 18 else "evening" if 18 <= h < 23 else "night"


def stats(entries):
    """Counts and averages. Averages use only entries where the score was given."""
    out = {"entries": len(entries), "days": len({e["at"][:10] for e in entries})}
    for k in ("mood", "energy", "focus"):
        vals = [e[k] for e in entries if e.get(k)]
        out[k] = round(sum(vals) / len(vals), 1) if vals else None
    out["struggles"] = Counter(s for e in entries for s in e.get("struggles", [])).most_common()
    out["hard_times"] = Counter(day_part(e["at"]) for e in entries if e.get("struggles")).most_common()
    out["helped"] = [e["helped"] for e in entries if e.get("helped")]
    return out


def for_claude(entries, limit=40):
    """Compact view of entries for a prompt, newest last."""
    return [{"when": date.fromisoformat(e["at"][:10]).strftime("%a %d %b ") + e["at"][11:], "said": e["text"][:800],
             **{k: e[k] for k in ("mood", "energy", "focus", "struggles", "helped") if e.get(k)}}
            for e in entries[-limit:]]


# ─── spoken requests about the journal ───────────────────────────────────────

_LOG = re.compile(r"^\W*(?:(?:show|read|open|see)\s+(?:me\s+)?)?(?:my\s+)?journal(?:\s+(?:log|entries|history))?\W*$", re.I)
_WEEK = re.compile(r"^\W*(?:(?:show|give|tell)\s+(?:me\s+)?)?(?:my\s+)?journal(?:\s+(?:for\s+)?(?:the\s+|this\s+|my\s+)?"
                   r"(?:week|insights?|patterns?|summary|recommendations?))\W*$", re.I)


def command(text):
    """'week' for patterns and next week's advice, 'log' to see entries, 'write' for just "journal"."""
    t = (text or "").strip()
    if _WEEK.match(t):
        return "week"
    if re.fullmatch(r"\W*journal\W*", t, re.I):
        return "write"
    return "log" if _LOG.match(t) else None
