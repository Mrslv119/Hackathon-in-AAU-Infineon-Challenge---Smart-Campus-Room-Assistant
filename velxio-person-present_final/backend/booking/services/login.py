"""Log_in_service: log_in_via_name_or_matrikelnummer_n_pass and log_in_via_NFC. The campus
system (external) decides; this service returns the caller or a rejection."""
from __future__ import annotations

from typing import Dict, List

from ..campus import CampusSystemService
from ..clock import SystemClock
from ..config import Config
from ..errors import ServiceError
from ..model import Caller
from ..storage.base import Storage

ATTEMPT_WINDOW_MS = 5 * 60 * 1000


class LogInService:
    def __init__(self, campus: CampusSystemService, storage: Storage, clock: SystemClock, config: Config) -> None:
        self.campus = campus
        self.storage = storage
        self.clock = clock
        self.max_attempts = config.login_attempts
        self._failures: Dict[str, List[int]] = {}  # account -> times of the failed attempts

    def _recent_failures(self, key: str, now: int) -> List[int]:
        recent = [t for t in self._failures.get(key, []) if now - t < ATTEMPT_WINDOW_MS]
        self._failures[key] = recent
        return recent

    def log_in_via_name_or_matrikelnummer_n_pass(self, name_or_matrikelnummer: object, password: object) -> Caller:
        if (not isinstance(name_or_matrikelnummer, str) or not isinstance(password, str)
                or not name_or_matrikelnummer.strip() or not password):
            raise ServiceError(400, "missing_credentials", "Please enter your account name and password.")
        key = name_or_matrikelnummer.strip().lower()
        now = self.clock.now()
        if len(self._recent_failures(key, now)) >= self.max_attempts:
            raise ServiceError(429, "too_many_attempts", "Too many failed attempts. Please wait a few minutes.")
        record = self.campus.is_valid_log_in_via_name_or_matrikelnummer_n_pass(name_or_matrikelnummer, password)
        if not record:
            self._failures[key].append(now)
            raise ServiceError(401, "rejected", "Wrong account name or password.")
        self._failures.pop(key, None)
        return self.storage.upsert_caller(record)

    def log_in_via_nfc(self, nfc_data: object) -> Caller:
        record = self.campus.is_valid_log_in_via_nfc(nfc_data) if isinstance(nfc_data, str) else None
        if not record:
            raise ServiceError(401, "rejected", "This card is not registered.")
        return self.storage.upsert_caller(record)
