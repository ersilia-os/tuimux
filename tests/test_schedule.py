"""Schedules, the routines registry and the run history."""

from datetime import datetime

from tuimux import routines, schedule


def test_schedule_phrases_and_slots():
    now = datetime(2026, 2, 10, 12, 0)  # a Tuesday
    weekly = schedule.parse("weekly mon,thu 09:00")
    assert schedule.last_slot(weekly, now) == datetime(2026, 2, 9, 9, 0)
    assert schedule.next_slot(weekly, now, 0) == datetime(2026, 2, 12, 9, 0)
    monthly = schedule.parse("monthly 31 08:00")  # clamps to the month's last day
    assert schedule.last_slot(monthly, now) == datetime(2026, 1, 31, 8, 0)
    assert schedule.next_slot(monthly, now, 0) == datetime(2026, 2, 28, 8, 0)
    jan1 = datetime(2026, 1, 1, 7, 0)  # before the slot: falls back into last year
    assert schedule.last_slot(monthly, jan1) == datetime(2025, 12, 31, 8, 0)
    weekdays = schedule.parse("weekdays 07:30")
    sunday = datetime(2026, 2, 15, 10, 0)
    assert schedule.last_slot(weekdays, sunday) == datetime(2026, 2, 13, 7, 30)
    every = schedule.parse("every 6h")
    assert schedule.next_slot(every, now, now.timestamp()) == datetime(2026, 2, 10, 18)
    for bad in ("", "weekly 09:00", "daily 25:00", "monthly 0 09:00", "every 0h"):
        try:
            schedule.parse(bad)
        except ValueError:
            continue
        raise AssertionError(f"{bad!r} should not parse")


def test_due_fires_once_and_not_at_creation():
    daily = schedule.parse("daily 09:00")
    at = lambda *a: datetime(2026, 2, *a).timestamp()
    created = at(10, 14, 0)  # added at 14:00, after today's slot
    assert not schedule.is_due(daily, created, at(10, 18, 0))
    assert schedule.is_due(daily, created, at(11, 9, 1))
    # away for three days: one run owed, not three; after it, nothing until the next
    assert schedule.is_due(daily, created, at(14, 12, 0))
    assert not schedule.is_due(daily, at(14, 12, 0), at(14, 20, 0))
    every = schedule.parse("every 2d")
    assert not schedule.is_due(every, created, created + 86400)
    assert schedule.is_due(every, created, created + 2 * 86400)


def test_registry_round_trip_keeps_awkward_prompts():
    prompt = '/lit "q" """ triple \\ back\n\tline $HOME `x` \x01'
    rs = [
        {
            "name": "lit",
            "host": "h",
            "login": "",
            "folder": "~/a b",
            "schedule": "daily 09:00",
            "enabled": False,
            "ask_done": False,
            "mode": "unattended",
            "permissions": "allow list",
            "allow": 'Read,Bash(gh "x" *)',
            "prompt": prompt,
        }
    ]
    routines.save_registry(rs)
    assert routines.load_registry() == rs
    # a routine written before ask_done/mode existed asks, and is interactive
    with open(routines.REGISTRY, "w") as f:
        f.write('[[routine]]\nname = "old"\nprompt = "/x"\nmode = "bogus"\n')
    old = routines.load_registry()[0]
    assert old["ask_done"] is True
    assert (old["mode"], old["allow"]) == ("interactive", "")
    # written before `permissions` existed: a list keeps "allow list"; with
    # no list nothing was allowed, so it gets "auto"
    assert routines.permissions({"allow": "Read"}) == "allow list"
    assert routines.permissions({"allow": ""}) == "auto"
    explicit = {"allow": "", "permissions": "allow list"}
    assert routines.permissions(explicit) == "allow list"
    assert old["permissions"] == "auto"
    # a state file from before opened/done existed still loads
    routines.save_state({"lit": {"since": 1.0, "last": None}})
    entry = {"since": 1.0, "last": None, "opened": False, "done": None, "runs": []}
    assert routines.load_state() == {"lit": entry}


def test_short_schedule_phrases():
    cases = {
        "weekly mon 09:00": "Mon 09:00",
        "weekly mon,thu 9:00": "Mon,Thu 09:00",
        "daily 08:00": "daily 08:00",
        "weekdays 07:30": "weekdays 07:30",
        "monthly 1 09:00": "monthly 1 09:00",
        "every  6h": "every 6h",
        "nonsense": "nonsense",
    }
    for phrase, short in cases.items():
        assert schedule.short(phrase) == short


def test_describe_reads_like_people_talk():
    cases = {
        "weekly mon 08:00": "Mondays · 08:00",
        "weekly mon,thu 08:00": "Mon & Thu · 08:00",
        "weekdays 08:30": "Weekdays · 08:30",
        "daily 07:00": "Daily · 07:00",
        "monthly 1 09:00": "Monthly · 1st · 09:00",
        "monthly 22 09:00": "Monthly · 22nd · 09:00",
        "every 6h": "Every 6 hours",
        "every 1d": "Every day",
        "nonsense": "nonsense",
    }
    for phrase, said in cases.items():
        assert schedule.describe(phrase) == said


def test_run_history_records_starts_failures_and_caps():
    entry = routines.new_entry(0)
    for i in range(10):
        routines.add_run(entry, float(i))
    assert len(entry["runs"]) == routines.HISTORY  # oldest dropped
    assert entry["runs"][0]["start"] == 2.0
    routines.add_run(entry, 20.0, failed=True)
    assert routines.current_run(entry)["start"] == 9.0  # a failed start isn't a run
    assert entry["runs"][-1]["failed"]
