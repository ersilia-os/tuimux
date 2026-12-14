"""The schedule language of routines: "daily 09:00", "weekly mon 09:00", …

`parse` reads a phrase into a `Schedule`; `last_slot`, `next_slot` and
`is_due` say when it falls; `describe` and `short` say it back in words.
"""

import calendar
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


@dataclass(frozen=True)
class Schedule:
    """A parsed schedule phrase.

    Attributes
    ----------
    kind : str
        ``"days"`` (fires at ``hh:mm`` on the given weekdays), ``"monthly"``
        or ``"every"``.
    hh, mm : int
        Time of day for ``days`` and ``monthly``.
    days : frozenset of int
        Weekdays, Monday = 0, for ``days``.
    dom : int
        Day of month for ``monthly`` (clamped to the month's last day).
    every : int
        Interval in seconds for ``every``.
    """

    kind: str
    hh: int = 0
    mm: int = 0
    days: frozenset = field(default_factory=frozenset)
    dom: int = 1
    every: int = 0


def _hhmm(text):
    m = _HHMM.match(text)
    if not m:
        raise ValueError(f"expected a time like 09:00, got {text!r}")
    return int(m.group(1)), int(m.group(2))


def parse(text):
    """Parse a schedule phrase.

    Parameters
    ----------
    text : str
        One of ``daily HH:MM``, ``weekdays HH:MM``, ``weekly mon[,thu…] HH:MM``,
        ``monthly D HH:MM``, ``every Nh`` or ``every Nd``.

    Returns
    -------
    Schedule

    Raises
    ------
    ValueError
        With a message fit to show the user.
    """
    words = (text or "").lower().split()
    if not words:
        raise ValueError("empty schedule")
    head, rest = words[0], words[1:]
    if head == "daily" and len(rest) == 1:
        return Schedule("days", *_hhmm(rest[0]), days=frozenset(range(7)))
    if head == "weekdays" and len(rest) == 1:
        return Schedule("days", *_hhmm(rest[0]), days=frozenset(range(5)))
    if head == "weekly" and len(rest) == 2:
        names = [d for d in rest[0].split(",") if d]
        bad = [d for d in names if d[:3] not in _DAYS]
        if not names or bad:
            raise ValueError("weekly needs days like mon or mon,thu")
        days = frozenset(_DAYS.index(d[:3]) for d in names)
        return Schedule("days", *_hhmm(rest[1]), days=days)
    if head == "monthly" and len(rest) == 2:
        if not rest[0].isdigit() or not 1 <= int(rest[0]) <= 31:
            raise ValueError("monthly needs a day of month from 1 to 31")
        return Schedule("monthly", *_hhmm(rest[1]), dom=int(rest[0]))
    if head == "every" and len(rest) == 1:
        m = re.match(r"^(\d+)([hd])$", rest[0])
        if not m or int(m.group(1)) == 0:
            raise ValueError("every needs an interval like 6h or 3d")
        unit = 3600 if m.group(2) == "h" else 86400
        return Schedule("every", every=int(m.group(1)) * unit)
    raise ValueError(
        "use daily 09:00, weekdays 09:00, weekly mon,thu 09:00, "
        "monthly 1 09:00, every 6h or every 3d"
    )


def _month_slot(year, month, s):
    day = min(s.dom, calendar.monthrange(year, month)[1])
    return datetime(year, month, day, s.hh, s.mm)


def last_slot(s, now):
    """The most recent scheduled time at or before `now` (None for ``every``).

    Parameters
    ----------
    s : Schedule
    now : datetime
        Local, naive.

    Returns
    -------
    datetime or None
    """
    if s.kind == "days":
        for back in range(8):
            d = now - timedelta(days=back)
            t = d.replace(hour=s.hh, minute=s.mm, second=0, microsecond=0)
            if d.weekday() in s.days and t <= now:
                return t
    if s.kind == "monthly":
        y, m = now.year, now.month
        t = _month_slot(y, m, s)
        if t > now:
            y, m = (y, m - 1) if m > 1 else (y - 1, 12)
            t = _month_slot(y, m, s)
        return t
    return None


def next_slot(s, now, last_run):
    """The next time this schedule fires after `now`.

    Parameters
    ----------
    s : Schedule
    now : datetime
        Local, naive.
    last_run : float
        Epoch seconds of the last run (``every`` counts from it).

    Returns
    -------
    datetime
    """
    if s.kind == "every":
        return datetime.fromtimestamp(last_run + s.every)
    if s.kind == "days":
        for ahead in range(8):
            d = now + timedelta(days=ahead)
            t = d.replace(hour=s.hh, minute=s.mm, second=0, microsecond=0)
            if d.weekday() in s.days and t > now:
                return t
    y, m = now.year, now.month
    t = _month_slot(y, m, s)
    if t <= now:
        y, m = (y, m + 1) if m < 12 else (y + 1, 1)
        t = _month_slot(y, m, s)
    return t


def is_due(s, last_run, now):
    """Whether a run is owed. However many slots were missed, it's one run.

    Parameters
    ----------
    s : Schedule
    last_run : float
        Epoch seconds of the last run (or of creation, for a new routine).
    now : float
        Epoch seconds.

    Returns
    -------
    bool
    """
    if s.kind == "every":
        return now - last_run >= s.every
    slot = last_slot(s, datetime.fromtimestamp(now))
    return slot is not None and last_run < slot.timestamp()


def _ordinal(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def describe(text):
    """A schedule phrase as people say it: "weekly mon 08:00" → "Mondays · 08:00".

    Parameters
    ----------
    text : str
        A schedule phrase.

    Returns
    -------
    str
        The readable form, or `text` unchanged if it doesn't parse.
    """
    try:
        s = parse(text)
    except ValueError:
        return text
    at = f"{s.hh:02d}:{s.mm:02d}"
    if s.kind == "every":
        n, unit = (
            (s.every // 86400, "day")
            if s.every % 86400 == 0
            else (s.every // 3600, "hour")
        )
        return f"Every {unit}" if n == 1 else f"Every {n} {unit}s"
    if s.kind == "monthly":
        return f"Monthly · {_ordinal(s.dom)} · {at}"
    if s.days == frozenset(range(7)):
        return f"Daily · {at}"
    if s.days == frozenset(range(5)):
        return f"Weekdays · {at}"
    if len(s.days) == 1:
        (d,) = s.days
        full = [
            "Mondays",
            "Tuesdays",
            "Wednesdays",
            "Thursdays",
            "Fridays",
            "Saturdays",
            "Sundays",
        ][d]
        return f"{full} · {at}"
    days = [_DAY_NAMES[d] for d in sorted(s.days)]
    joined = ", ".join(days[:-1]) + " & " + days[-1]
    return f"{joined} · {at}"


def short(text):
    """A schedule phrase in a few characters: "Mon 09:00", "daily 08:00", "every 6h".

    Parameters
    ----------
    text : str
        A schedule phrase.

    Returns
    -------
    str
        The short form, or `text` unchanged if it doesn't parse.
    """
    try:
        s = parse(text)
    except ValueError:
        return text
    at = f"{s.hh:02d}:{s.mm:02d}"
    if s.kind == "every":
        return " ".join(text.lower().split())
    if s.kind == "monthly":
        return f"monthly {s.dom} {at}"
    if s.days == frozenset(range(7)):
        return f"daily {at}"
    if s.days == frozenset(range(5)):
        return f"weekdays {at}"
    return ",".join(_DAY_NAMES[d] for d in sorted(s.days)) + f" {at}"
