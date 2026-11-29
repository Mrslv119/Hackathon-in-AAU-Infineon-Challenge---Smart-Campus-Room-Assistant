"""Time in milliseconds since 1970, and the conversions to and from the server's local time.

The API talks in local dates ("2030-06-10") and times ("09:30") of the server's time zone;
everything inside the backend is milliseconds since 1970 (as it will be in a database).
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta, timezone
from typing import Optional


class SystemClock:
    def now(self) -> int:
        return int(time.time() * 1000)


_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_TIME = re.compile(r"^(\d{1,2}):(\d{2})$")


def parse_local(date: object, hm: object) -> Optional[int]:
    """Local date "YYYY-MM-DD" and time "H:MM" to milliseconds; None when either is not a real date/time.
    "24:00" is the midnight that ends the date (the start of the next day)."""
    d = _DATE.match(date) if isinstance(date, str) else None
    t = _TIME.match(hm) if isinstance(hm, str) else None
    if not d or not t:
        return None
    try:
        if (int(t.group(1)), int(t.group(2))) == (24, 0):
            value = datetime(int(d.group(1)), int(d.group(2)), int(d.group(3))) + timedelta(days=1)
        else:
            value = datetime(int(d.group(1)), int(d.group(2)), int(d.group(3)), int(t.group(1)), int(t.group(2)))
        return int(round(value.timestamp() * 1000))
    except (ValueError, OverflowError, OSError):
        return None


def _local(ms: float) -> datetime:
    return datetime.fromtimestamp(ms / 1000)


def local_date(ms: float) -> str:
    return _local(ms).strftime("%Y-%m-%d")


def local_hm(ms: float) -> str:
    return _local(ms).strftime("%H:%M")


def minutes_of_day(ms: float) -> float:
    d = _local(ms)
    return d.hour * 60 + d.minute + d.second / 60


def minutes_into_day_of(ms: float, reference_ms: float) -> float:
    """Minutes from the local midnight that starts the day of reference_ms to ms: 1440 at the next midnight."""
    midnight = _local(reference_ms).replace(hour=0, minute=0, second=0, microsecond=0)
    return (_local(ms) - midnight).total_seconds() / 60


def local_end_hm(start_ms: float, end_ms: float) -> str:
    """The time an interval ends, as the API writes it: "24:00" for the midnight that ends the day it started on."""
    return "24:00" if minutes_into_day_of(end_ms, start_ms) == 24 * 60 else local_hm(end_ms)


def iso(ms: float) -> str:
    """Like JavaScript's Date.toISOString(): 2030-06-10T08:00:00.000Z."""
    whole = int(ms)
    return datetime.fromtimestamp(whole // 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (whole % 1000)
