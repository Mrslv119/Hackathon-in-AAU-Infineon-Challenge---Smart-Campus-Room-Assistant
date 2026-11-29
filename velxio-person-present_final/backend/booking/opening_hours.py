"""Stand-in for the external Opening_hours_service: rooms are open from 7 am till midnight and a
reservation lasts no more than 4 hours. Times are interpreted in the server's time zone."""
from __future__ import annotations

import re

from .clock import minutes_into_day_of, minutes_of_day

_HM = re.compile(r"^(\d{1,2}):(\d{2})$")


def parse_hm(text: str) -> float:
    match = _HM.match(text or "")
    return int(match.group(1)) * 60 + int(match.group(2)) if match else float("nan")


class OpeningHoursService:
    def __init__(self, open_time: str, close_time: str, max_reservation_minutes: float) -> None:
        self.open_time = open_time
        self.close_time = close_time
        self._open = parse_hm(open_time)
        self._close = parse_hm(close_time)
        if self._close == 0:
            self._close = 24 * 60  # closing at 00:00 means midnight, the end of the day
        self.max_minutes = max_reservation_minutes

    def is_open(self, resource: object, start: int, end: int) -> bool:
        """Is the whole interval inside the opening hours of the day it starts on?
        It may end at the midnight that closes that day."""
        return minutes_of_day(start) >= self._open and minutes_into_day_of(end, start) <= self._close

    def is_valid_duration(self, start: int, end: int) -> bool:
        minutes = (end - start) / 60000
        return 0 < minutes <= self.max_minutes
