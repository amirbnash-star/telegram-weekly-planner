from datetime import date, datetime

from life import DEFAULT_LIFE, build_plan, merge_life, parse_days, to_min, week_stats

MONDAY = date(2026, 12, 7)


def _overlaps(items):
    spans = sorted((to_min(i["start"]), to_min(i["end"])) for i in items)
    return any(b[0] < a[1] for a, b in zip(spans, spans[1:]))


def test_parse_days():
    assert parse_days("weekdays") == [0, 1, 2, 3, 4]
    assert parse_days("mon-wed") == [0, 1, 2]
    assert parse_days("fri-mon") == [0, 4, 5, 6]
    assert parse_days("tue,thu") == [1, 3]
    assert parse_days("daily") == [0, 1, 2, 3, 4, 5, 6]


def test_merge_life_keeps_user_values():
    life = merge_life({"day_end": "22:00"})
    assert life["day_end"] == "22:00"
    assert life["areas"] == DEFAULT_LIFE["areas"]


def test_default_week_meets_area_targets_without_overlaps():
    plan = build_plan(MONDAY, merge_life(None), [], [])
    assert plan["overflow"] == []
    for d in plan["days"]:
        assert not _overlaps(d["items"]), d["date"]
    for key, area in DEFAULT_LIFE["areas"].items():
        mins = sum(to_min(i["end"]) - to_min(i["start"])
                   for d in plan["days"] for i in d["items"] if i.get("area") == key)
        assert mins >= area["hours"] * 60, key


def test_areas_respect_preferred_time_and_work_hours():
    plan = build_plan(MONDAY, merge_life(None), [], [])
    for d in plan["days"]:
        for i in d["items"]:
            if i["kind"] != "area":
                continue
            if i["area"] in ("partner", "side"):
                assert i["start"] >= "18:00"
            if date.fromisoformat(d["date"]).weekday() < 5:
                # nothing booked inside work hours (+ buffer) on weekdays
                assert not ("08:30" <= i["start"] < "16:40"), (d["date"], i)


def test_family_time_goes_to_weekend():
    plan = build_plan(MONDAY, merge_life(None), [], [])
    days = [date.fromisoformat(d["date"]).weekday() for d in plan["days"]
            for i in d["items"] if i.get("area") == "family"]
    assert days and all(wd >= 5 for wd in days)


def test_tasks_routed_by_category():
    tasks = [
        {"id": 1, "title": "Write report", "category": "deep", "duration_minutes": 120, "priority": "high"},
        {"id": 2, "title": "Buy present", "category": "personal", "duration_minutes": 30},
        {"id": 3, "title": "Ship landing page", "category": "side", "duration_minutes": 90},
        {"id": 4, "title": "Old", "category": "deep", "done": True},
    ]
    plan = build_plan(MONDAY, merge_life(None), tasks, [])
    work = [w["title"] for d in plan["days"] for w in d["work_list"]]
    assert work == ["Write report"]
    personal = [i for d in plan["days"] for i in d["items"] if i.get("task_id") == 2]
    assert len(personal) == 1
    side = [t for d in plan["days"] for i in d["items"] if i.get("area") == "side" for t in i.get("tasks", [])]
    assert side == ["Ship landing page"]


def test_events_block_time():
    events = [{"date": "2026-12-07", "start": "18:00", "end": "21:00", "title": "Dinner out"}]
    plan = build_plan(MONDAY, merge_life(None), [], events)
    mon = plan["days"][0]
    assert any(i["title"] == "Dinner out" for i in mon["items"])
    assert not _overlaps(mon["items"])


def test_nothing_planned_in_the_past_today():
    now = datetime(2026, 12, 7, 19, 0)
    plan = build_plan(MONDAY, merge_life(None), [], [], now=now)
    for i in plan["days"][0]["items"]:
        if i["kind"] == "area":
            assert i["start"] >= "19:00"


def test_week_stats_counts_status():
    plan = build_plan(MONDAY, merge_life(None), [], [])
    ex = [i for d in plan["days"] for i in d["items"] if i.get("area") == "exercise"]
    ex[0]["status"] = "done"
    ex[1]["status"] = "skipped"
    s = week_stats(plan)["exercise"]
    assert s["planned"] == len(ex) and s["done"] == 1 and s["skipped"] == 1


def test_personal_tasks_avoid_pre_work_gap():
    tasks = [{"id": 2, "title": "Buy present", "category": "personal", "duration_minutes": 30}]
    plan = build_plan(MONDAY, merge_life(None), tasks, [])
    item = next(i for d in plan["days"] for i in d["items"] if i.get("task_id") == 2)
    assert item["start"] >= "10:00"
