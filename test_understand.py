from datetime import date

import pytest

import understand as u
import voice

TODAY = date(2026, 12, 14)   # a Monday


def test_priority():
    assert u.parse_priority("High") == "high"
    assert u.parse_priority("it's urgent") == "high"
    assert u.parse_priority("not that important") == "low"
    assert u.parse_priority("no rush") == "low"
    assert u.parse_priority("medium please") == "medium"
    assert u.parse_priority("Friday") is None


def test_minutes():
    assert u.parse_minutes("half an hour") == 30
    assert u.parse_minutes("about two hours") == 120
    assert u.parse_minutes("an hour and a half") == 90
    assert u.parse_minutes("1.5 hours") == 90
    assert u.parse_minutes("45 minutes") == 45
    assert u.parse_minutes("forty-five minutes") == 45
    assert u.parse_minutes("an hour") == 60
    assert u.parse_minutes("2 hours 30 minutes") == 150
    assert u.parse_minutes("a couple of hours") == 120
    assert u.parse_minutes("Friday") is None
    assert u.parse_minutes("45", bare=True) == 45
    assert u.parse_minutes("2", bare=True) == 120
    assert u.parse_minutes("2") is None


def test_category():
    assert u.parse_category("work") == "deep"
    assert u.parse_category("it's personal") == "personal"
    assert u.parse_category("side project") == "side"
    assert u.parse_category("a phone call") == "calls"
    assert u.parse_category("emails") == "admin"
    assert u.guess_category("Call the bank") == "calls"
    assert u.guess_category("Buy milk") is None


def test_when():
    assert u.parse_when("tomorrow", TODAY) == {"day": "2026-12-15"}
    assert u.parse_when("Friday at 3", TODAY) == {"day": "2026-12-18", "time": "15:00"}
    assert u.parse_when("on Friday at 3 p.m.", TODAY) == {"day": "2026-12-18", "time": "15:00"}
    assert u.parse_when("tomorrow evening", TODAY) == {"day": "2026-12-15", "part": "evening"}
    assert u.parse_when("tonight", TODAY) == {"day": "2026-12-14", "part": "evening"}
    assert u.parse_when("at 10:30", TODAY) == {"time": "10:30"}
    assert u.parse_when("any time", TODAY) == {"any": True}
    assert u.parse_when("this weekend", TODAY)["day"] == "2026-12-19"
    assert u.parse_when("Monday", TODAY)["day"] == "2026-12-21"      # next Monday, not today
    assert u.parse_when("by Thursday", TODAY) == {"deadline": "2026-12-17"}
    assert u.parse_when("the 20th", TODAY)["day"] == "2026-12-20"
    assert u.parse_when("high", TODAY) == {}
    assert u.parse_when("book 2 tickets", TODAY) == {}


def test_answer_can_hold_several_fields():
    a = u.parse_answer("high, about an hour, tomorrow evening", "priority", TODAY)
    assert a == {"priority": "high", "minutes": 60, "when": {"day": "2026-12-15", "part": "evening"}}
    assert u.parse_answer("45", "minutes", TODAY) == {"minutes": 45}
    assert u.parse_answer("blah blah", "priority", TODAY) == {}


def test_yes_no_skip():
    assert u.yes_no("Yes please") is True
    assert u.yes_no("yeah do it") is True
    assert u.yes_no("No") is False
    assert u.yes_no("yesterday I called mum") is None
    assert u.is_skip("skip")
    assert u.is_skip("I don't know") is False or u.is_skip("don't know")
    assert u.is_skip_all("skip the rest")
    assert u.is_skip_all("just plan it")


def test_commands():
    assert u.parse_command("Show my list.") == "list"
    assert u.parse_command("what are my tasks") == "list"
    assert u.parse_command("What's on today?") == "today"
    assert u.parse_command("What should I do now?") == "now"
    assert u.parse_command("Plan my week") == "plan"
    assert u.parse_command("Can you plan next week please") == "plan_next"
    assert u.parse_command("weekly review") == "review"
    assert u.parse_command("turn on briefs") == "briefs_on"
    assert u.parse_command("Call the bank") is None
    assert u.parse_command("plan the party") is None


def test_update():
    assert u.parse_update("make 3 high priority", TODAY) == (3, {"priority": "high"})
    assert u.parse_update("move 4 to Friday", TODAY) == (4, {"when": {"day": "2026-12-18"}})
    assert u.parse_update("task 2 takes two hours", TODAY) == (2, {"minutes": 120})
    assert u.parse_update("make dinner", TODAY) is None


def test_delete_numbers():
    assert voice.parse_delete_numbers("delete 3") == [3]
    assert voice.parse_delete_numbers("remove two and four from my list") == [2, 4]
    assert voice.parse_delete_numbers("remove the stain from the carpet") is None


def test_local_actions_read_details_and_keep_titles():
    acts = u.local_actions("Call the bank tomorrow at 10, it's urgent, and email Sarah", TODAY, voice.split_tasks)
    assert acts == [
        {"type": "add_task", "title": "Call the bank", "category": "calls", "priority": "high",
         "when": {"day": "2026-12-15", "time": "10:00"}},
        {"type": "add_task", "title": "Email Sarah", "category": "admin"},
    ]
    acts = u.local_actions("Go to the gym on Friday at 6 p.m. for an hour and a half", TODAY, voice.split_tasks)
    assert acts == [{"type": "add_task", "title": "Go to the gym", "minutes": 90,
                     "when": {"day": "2026-12-18", "time": "18:00"}}]
    acts = u.local_actions("Finish the report by Thursday", TODAY, voice.split_tasks)
    assert acts == [{"type": "add_task", "title": "Finish the report", "when": {"deadline": "2026-12-17"}}]
    assert u.local_actions("Buy milk", TODAY, voice.split_tasks) == [{"type": "add_task", "title": "Buy milk"}]


def test_detail_only_pieces_join_the_task_before():
    acts = u.local_actions("Fix the bike on Saturday morning for two hours, it's personal", TODAY, voice.split_tasks)
    assert acts == [{"type": "add_task", "title": "Fix the bike", "minutes": 120, "category": "personal",
                     "when": {"day": "2026-12-19", "part": "morning"}}]


def test_clean_ai_actions_drops_bad_values():
    raw = [
        {"type": "add_task", "title": "Gym", "numbers": [], "priority": "", "minutes": 60, "category": "personal",
         "day": "2026-12-15", "time": "25:00", "end_time": "", "part": "evening", "deadline": "not a date",
         "command": "", "question": ""},
        {"type": "complete", "title": "", "numbers": [1, 99], "priority": "", "minutes": 0, "category": "",
         "day": "", "time": "", "end_time": "", "part": "", "deadline": "", "command": "", "question": ""},
        {"type": "delete", "title": "", "numbers": [42], "priority": "", "minutes": 0, "category": "",
         "day": "", "time": "", "end_time": "", "part": "", "deadline": "", "command": "", "question": ""},
        {"type": "add_event", "title": "Dentist", "numbers": [], "priority": "", "minutes": 0, "category": "",
         "day": "2026-12-18", "time": "", "end_time": "", "part": "", "deadline": "", "command": "", "question": ""},
        {"type": "rm -rf", "title": "x"},
    ]
    assert u.clean_ai_actions(raw, 3, TODAY) == [
        {"type": "add_task", "title": "Gym", "minutes": 60, "category": "personal",
         "when": {"day": "2026-12-15", "part": "evening"}},
        {"type": "complete", "numbers": [1]},
        {"type": "add_task", "title": "Dentist", "when": {"day": "2026-12-18"}},
    ]


def _one(text):
    acts = u.local_actions(text, TODAY, voice.split_tasks)
    assert len(acts) == 1, acts
    return acts[0]


def _event(title, day, start, end):
    when = {"day": day, "time": start} if day else {"time": start}
    return {"type": "add_event", "title": title, "when": when, "end_time": end}


@pytest.mark.parametrize("said, title, day, start, end", [
    ("Dentist on Friday from 2 to 3", "Dentist", "2026-12-18", "14:00", "15:00"),          # README, /faq voice
    ("Dentist on Friday from two to three.", "Dentist", "2026-12-18", "14:00", "15:00"),
    ("Dentist on Friday, from 2 to 3", "Dentist", "2026-12-18", "14:00", "15:00"),
    ("Dentist Friday 2-3pm", "Dentist", "2026-12-18", "14:00", "15:00"),
    ("Dentist Friday 2 – 3:30 p.m.", "Dentist", "2026-12-18", "14:00", "15:30"),
    ("Meet Sam from 2 to 3 on Friday at the library", "Meet Sam at the library", "2026-12-18", "14:00", "15:00"),
    ("Workshop tomorrow from 9 to 5", "Workshop", "2026-12-15", "09:00", "17:00"),
    ("Lunch with Mum tomorrow from 11 to 1", "Lunch with Mum", "2026-12-15", "11:00", "13:00"),
    ("Lunch with Mum tomorrow from noon to 2", "Lunch with Mum", "2026-12-15", "12:00", "14:00"),
    ("Training tomorrow 11 to 1pm", "Training", "2026-12-15", "11:00", "13:00"),
    ("Cinema tonight from 8 to 10", "Cinema", "2026-12-14", "20:00", "22:00"),
    ("Swim tomorrow morning from 6 to 7", "Swim", "2026-12-15", "06:00", "07:00"),
    ("Swim tomorrow 07:00 to 08:00", "Swim", "2026-12-15", "07:00", "08:00"),
    ("Team call 14:00-15:30", "Team call", None, "14:00", "15:30"),
    ("Dentist on Friday from 2 until 3", "Dentist", "2026-12-18", "14:00", "15:00"),
])
def test_start_and_end_time_make_an_appointment(said, title, day, start, end):
    assert _one(said) == _event(title, day, start, end)


def test_appointment_next_to_a_task():
    assert u.local_actions("Dentist on Friday from 2 to 3 and buy milk", TODAY, voice.split_tasks) == [
        _event("Dentist", "2026-12-18", "14:00", "15:00"), {"type": "add_task", "title": "Buy milk"}]
    # "meeting" also answers "what kind of task?", but here it names the appointment
    assert u.local_actions("Buy milk, meeting Friday 2-3pm", TODAY, voice.split_tasks) == [
        {"type": "add_task", "title": "Buy milk"}, _event("Meeting", "2026-12-18", "14:00", "15:00")]
    assert _one("Dentist on Friday, it's from 2 to 3") == _event("Dentist", "2026-12-18", "14:00", "15:00")


@pytest.mark.parametrize("said", [
    "Cut screen time from 3 to 2 hours",
    "Raise the price from 5 to 10",                      # no day: these may not be times
    "Look at flats from 2 to 3 bedrooms on Friday",
    "Read 10 to 15 pages tomorrow",
    "Work Monday to Friday from 9 to 5",                 # several days: one appointment would be wrong
    "Football every Friday from 7 to 9",
    "Finish the report by Friday 2pm to 3pm",
    "Gym on Friday, read a book from 2 to 3",            # Friday belongs to the gym
    "Party on Friday from 5 to 12",
    "Night shift tomorrow 11pm to 1am",                  # ends the next day: /event can't hold it
])
def test_other_ranges_stay_tasks(said):
    assert all(a["type"] == "add_task" for a in u.local_actions(said, TODAY, voice.split_tasks))


@pytest.mark.parametrize("said, title, when", [
    ("Dentist on 5 January at 3pm", "Dentist", {"day": "2027-01-05", "time": "15:00"}),
    ("Dentist on January 5th at 3", "Dentist", {"day": "2027-01-05", "time": "15:00"}),
    ("Dentist on the 5th of January", "Dentist", {"day": "2027-01-05"}),
    ("Dentist on Jan. 5 at 10:30", "Dentist", {"day": "2027-01-05", "time": "10:30"}),
    ("Dentist on January 5th, 2027 at 3pm", "Dentist", {"day": "2027-01-05", "time": "15:00"}),
    ("Dentist on Tuesday 5 January", "Dentist", {"day": "2027-01-05"}),
    ("Dentist on Tuesday, January 5th at 3pm", "Dentist", {"day": "2027-01-05", "time": "15:00"}),
    ("Dentist on Tuesday the 5th of January", "Dentist", {"day": "2027-01-05"}),
    ("Exam on the 12th of March", "Exam", {"day": "2027-03-12"}),            # was 12 January's "the 12th"
    ("Party on 20 December in the evening", "Party", {"day": "2026-12-20", "part": "evening"}),
    ("Picnic on 5 May", "Picnic", {"day": "2027-05-05"}),
    ("Party on 14 December", "Party", {"day": "2026-12-14"}),                # today
    ("Party on 13 December", "Party", {"day": "2027-12-13"}),                # already gone: next year's
    ("Leap party on 29 February", "Leap party", {"day": "2028-02-29"}),
    ("Submit tax return before January 31", "Submit tax return", {"deadline": "2027-01-31"}),
    ("Send the invoice by Friday 8 January", "Send the invoice", {"deadline": "2027-01-08"}),
    ("Pay rent on the 1st", "Pay rent", {"day": "2027-01-01"}),
])
def test_calendar_dates(said, title, when):
    assert _one(said) == {"type": "add_task", "title": title, "when": when}


def test_calendar_date_with_start_and_end_time():
    assert _one("Dentist on 5 January from 2 to 3") == _event("Dentist", "2027-01-05", "14:00", "15:00")
    assert _one("Dentist from 2 to 3 on January 5th") == _event("Dentist", "2027-01-05", "14:00", "15:00")


@pytest.mark.parametrize("said", [
    "Holiday from 5 to 12 January",                      # several days: ask, don't pick one
    "Holiday 5–12 January",
    "Holiday from 5 January to 12 January",
    "Holiday from the 5th to the 12th of March",
    "Conference January 5-7",
    "Dentist on 31 February at 3pm",                     # no such day
    "Dentist on 31 February 2-3pm",
    "Plan budget for January 2027",
    "Practise the march 5 times",
    "Tell Sam 2 may be late",
])
def test_no_single_calendar_date(said):
    assert _one(said) == {"type": "add_task", "title": said}


def test_calendar_date_as_an_answer_or_a_move():
    for said in ("5 January", "on January 5th", "the 5th of January", "the 5th"):
        assert u.looks_like_answer(said), said
        assert u.parse_answer(said, "when", TODAY) == {"when": {"day": "2027-01-05"}}, said
    assert not u.looks_like_answer("read the 2nd chapter")
    assert u.parse_update("move 4 to 5 January", TODAY) == (4, {"when": {"day": "2027-01-05"}})
    assert u.parse_update("move 4 to January 5th at 3pm", TODAY) == (4, {"when": {"day": "2027-01-05", "time": "15:00"}})
