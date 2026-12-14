"""Voice notes → task titles: local Whisper transcription + simple task splitting."""

import os
import re
import threading

WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small")

_model = None
_model_lock = threading.Lock()


def _get_model():
    global _model
    with _model_lock:
        if _model is None:
            from faster_whisper import WhisperModel  # heavy import, load on first use
            _model = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")
        return _model


SAMPLE_RATE = 16000


# What Telegram voice notes and normal audio files use; anything else is refused.
ALLOWED_CODECS  = {"opus", "vorbis", "mp3", "mp3float", "aac", "flac", "pcm_s16le"}
MIN_RATE, MAX_RATE = 8000, 48000
MAX_CHANNELS    = 2
MAX_FRAME_SECONDS = 1.0   # real codecs use frames of ~20–120 ms


class AudioRejected(ValueError):
    pass


def load_audio(path, max_seconds):
    """Decode at most max_seconds of audio to 16 kHz mono float32.

    Checks the codec, sample rate and channels first, and every frame's size
    before resampling it, so a crafted file can't make us decode or hold more
    than the limit.
    """
    import av
    import numpy as np

    limit = int(max_seconds * SAMPLE_RATE)
    chunks, total = [], 0
    with av.open(path, metadata_errors="ignore") as container:
        if not container.streams.audio:
            raise AudioRejected("no audio stream")
        stream = container.streams.audio[0]
        ctx = stream.codec_context
        if ctx.name not in ALLOWED_CODECS:
            raise AudioRejected(f"codec {ctx.name}")
        if not (MIN_RATE <= (ctx.sample_rate or 0) <= MAX_RATE) or not (1 <= (ctx.channels or 0) <= MAX_CHANNELS):
            raise AudioRejected("unexpected sample rate or channels")
        resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
        for frame in container.decode(stream):
            rate = frame.sample_rate or 0
            if not (MIN_RATE <= rate <= MAX_RATE) or frame.samples > rate * MAX_FRAME_SECONDS:
                raise AudioRejected("unexpected frame")
            for out in resampler.resample(frame):
                arr = out.to_ndarray().reshape(-1)[: limit - total]
                chunks.append(arr)
                total += arr.size
                if total >= limit:
                    break
            if total >= limit:
                break
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks).astype(np.float32) / 32768.0


def transcribe(path, max_seconds=180):
    """Blocking: transcript of the first max_seconds of an audio file (Telegram .oga works directly)."""
    audio = load_audio(path, max_seconds)
    if audio.size == 0:
        return ""
    segments, _info = _get_model().transcribe(audio, beam_size=5, vad_filter=True)
    return " ".join(s.text.strip() for s in segments).strip()


# Separators between tasks: sentence ends, commas/semicolons, and joining words.
# A full stop or comma between digits ("10.30", "1,5") is not a separator,
# and "an hour and a half" is one duration.
_SPLIT_RE = re.compile(
    r"(?<!\d)[.!?;,\n]+|[.!?;,\n]+(?!\d)|\b(?:and then|and also|and(?! a half)|then|also|plus)\b",
    re.IGNORECASE,
)

# Filler at the start of a piece that isn't part of the task itself.
_LEAD_RE = re.compile(
    r"^(?:(?:ok(?:ay)?|so|um+|uh+|er+|right|well|oh)\b[\s,]*)*"
    r"(?:(?:i|we)\s+(?:need|have|want|got|must|should)\s+(?:to\s+)?"
    r"|(?:i|we)\s+(?:must|should)\s+"
    r"|(?:i'?ve|we'?ve)\s+got\s+to\s+"
    r"|(?:please\s+)?(?:remind me|remember)\s+to\s+"
    r"|(?:don'?t forget|need)\s+to\s+"
    r"|(?:add|new task)[:\s]+)?",
    re.IGNORECASE,
)

_FILLER_ONLY = re.compile(r"^(?:um+|uh+|er+|ok(?:ay)?|so|right|well|oh)?$", re.IGNORECASE)


def split_tasks(text):
    """Split a spoken transcript into short task titles."""
    tasks = []
    text = re.sub(r"\b([ap])\.m\.?", r"\1m", text, flags=re.IGNORECASE)   # "3 p.m." is not a sentence end
    for piece in _SPLIT_RE.split(text):
        piece = piece.strip(" \t-–—:\"'")
        piece = _LEAD_RE.sub("", piece).strip(" \t-–—:,")
        if not piece or _FILLER_ONLY.match(piece):
            continue
        tasks.append(piece[0].upper() + piece[1:])
    return tasks


# ─── "done 2 and 5": completing tasks by their /list numbers ──────────────────

_NUMBER_WORDS = {w: n for n, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen twenty".split())}
_NUMBER_WORDS.update({"to": None, "too": None, "for": None})   # never numbers here: too ambiguous
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50}

_DONE_TRIGGER = re.compile(
    r"\b(done|did|complete|completed|finished|finish|tick(?:ed)?(?: off)?|check(?:ed)? off|cross(?:ed)? off|mark)\b",
    re.IGNORECASE,
)
# Words that can sit around the numbers in a completion command.
_DONE_FILLER = set("""
done did complete completed finished finish tick ticked off check checked cross crossed mark marked
task tasks number numbers no and the i i've ive we have has had is are were was already both all
as them it now just also so okay ok please yes yeah right well um uh er been got with of
""".split())


def _tokens(text):
    return re.findall(r"[a-z]+(?:'[a-z]+)?|\d+", text.lower())


def _numbers_command(text, trigger, filler):
    """Numbers in a short '<trigger> 2 and 5' command, or None if it says anything else."""
    if not trigger.search(text):
        return None
    numbers, i = [], 0
    toks = _tokens(text)
    while i < len(toks):
        t = toks[i]
        if t.isdigit():
            numbers.append(int(t))
        elif t in _TENS:
            n = _TENS[t]
            if i + 1 < len(toks) and (_NUMBER_WORDS.get(toks[i + 1]) or 0) in range(1, 10):
                n += _NUMBER_WORDS[toks[i + 1]]
                i += 1
            numbers.append(n)
        elif _NUMBER_WORDS.get(t) is not None:
            numbers.append(_NUMBER_WORDS[t])
        elif t not in filler:
            return None          # a content word: this is a task, not a command
        i += 1
    numbers = [n for n in dict.fromkeys(numbers) if n > 0]
    return numbers or None


def parse_done_numbers(text):
    """List of /list numbers if the text says those tasks are done, else None.

    Only a short command counts: a completion word, numbers, and filler words.
    Anything else ("finish the report by 5") is treated as a new task.
    """
    return _numbers_command(text, _DONE_TRIGGER, _DONE_FILLER)


_DELETE_TRIGGER = re.compile(r"\b(delete|remove|drop|scrap|bin|erase)\b", re.IGNORECASE)
_DELETE_FILLER = _DONE_FILLER | set("delete deleted remove removed drop scrap bin erase from my list get rid".split())


def parse_delete_numbers(text):
    """List of /list numbers if the text says to delete those tasks ("delete 3", "remove 2 and 4")."""
    return _numbers_command(text, _DELETE_TRIGGER, _DELETE_FILLER)
