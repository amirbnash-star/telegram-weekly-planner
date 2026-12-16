"""What the bot stores about one person: find it, summarise it, copy it, erase it.

Files are found by name (`<kind>_<user id>.json`), so a new kind of file is covered without a change here.
"""

import json
import os
import re

# kind of file → (one, many); anything else is listed as "other"
COUNTED = {
    "tasks": ("task", "tasks"),
    "events": ("event", "events"),
    "days": ("planned day", "planned days"),
    "reviews": ("weekly review", "weekly reviews"),
    "journal": ("journal entry", "journal entries"),
    "journal_weeks": ("weekly journal summary", "weekly journal summaries"),
}


def user_files(data_dir, user_id):
    """{kind: path} for every file that belongs to this user, and nobody else."""
    if not os.path.isdir(data_dir):
        return {}
    pattern = re.compile(rf"([a-z_]+)_{int(user_id)}\.json")
    found = {}
    for name in sorted(os.listdir(data_dir)):
        if m := pattern.fullmatch(name):
            found[m.group(1)] = os.path.join(data_dir, name)
    return found


def collect(data_dir, user_id):
    """{kind: contents}. A file that can't be read as JSON is included as plain text."""
    out = {}
    for kind, path in user_files(data_dir, user_id).items():
        with open(path, encoding="utf-8", errors="replace") as f:
            raw = f.read()
        try:
            out[kind] = json.loads(raw)
        except ValueError:
            out[kind] = raw
    return out


def summary(data):
    """Lines such as "3 tasks", for the kinds that have something in them."""
    lines = []
    for kind, (one, many) in COUNTED.items():
        items = data.get(kind)
        if isinstance(items, (list, dict)) and (n := len(items)):
            lines.append(f"{n} {one if n == 1 else many}")
    if "config" in data:
        lines.append("your settings")
    if any(kind != "config" and (kind not in COUNTED or isinstance(items, str)) for kind, items in data.items()):
        lines.append("planning records")
    return lines


def export_bytes(data, user_id, when):
    doc = {"telegram_user_id": user_id, "exported_at": when, **data}
    return json.dumps(doc, indent=2, ensure_ascii=False).encode("utf-8")


def erase(data_dir, user_id):
    """Delete every file that belongs to this user. Returns how many were removed."""
    files = user_files(data_dir, user_id)
    for path in files.values():
        os.remove(path)
    return len(files)
