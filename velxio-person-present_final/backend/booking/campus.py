"""Stand-in for the external Campus_system_service. A real deployment would call the campus
directory; here the accounts come from seed.json. Passwords are kept only as salted hashes."""
from __future__ import annotations

import hashlib
import hmac
import os
from typing import Dict, List, Optional


def _hash_password(password: str, salt: bytes) -> bytes:
    data = str(password).encode("utf-8")
    if hasattr(hashlib, "scrypt"):
        return hashlib.scrypt(data, salt=salt, n=16384, r=8, p=1, dklen=32)
    return hashlib.pbkdf2_hmac("sha256", data, salt, 200_000, 32)


class _Account:
    def __init__(self, user: dict) -> None:
        self.record = {
            "id": user["id"],
            "name": user["name"],
            "email": user.get("email") or "",
            "role": "staff" if user.get("role") == "staff" else "student",
            "matrikelnummer": user.get("matrikelnummer") or None,
        }
        self.login = str(user.get("login") or "").lower()
        self.email = str(user.get("email") or "").lower()
        self.matrikelnummer = str(user["matrikelnummer"]) if user.get("matrikelnummer") else None
        self.salt = os.urandom(16)
        self.hash = _hash_password(user["password"], self.salt)
        self.nfc = {str(tag).lower() for tag in (user.get("nfc") or [])}


class CampusSystemService:
    def __init__(self, users: List[dict]) -> None:
        self._accounts = [_Account(u) for u in users]
        self._dummy_salt = os.urandom(16)
        self._dummy_hash = _hash_password("no such user", self._dummy_salt)

    def all_records(self) -> List[Dict]:
        return [dict(a.record) for a in self._accounts]

    def is_valid_log_in_via_name_or_matrikelnummer_n_pass(self, name_or_matrikelnummer: object, password: object) -> Optional[Dict]:
        """The caller's record, or None (rejection)."""
        key = str(name_or_matrikelnummer or "").strip().lower()
        account = None
        if key:
            account = next((a for a in self._accounts if key in (a.login, a.email) or (a.matrikelnummer and a.matrikelnummer == key)), None)
        # Always compute a hash so an unknown account takes as long as a wrong password.
        salt = account.salt if account else self._dummy_salt
        given = _hash_password(str(password), salt)
        expected = account.hash if account else self._dummy_hash
        matches = hmac.compare_digest(given, expected)
        return dict(account.record) if account and matches else None

    def is_valid_log_in_via_nfc(self, nfc_data: object) -> Optional[Dict]:
        tag = str(nfc_data or "").strip().lower()
        account = next((a for a in self._accounts if tag in a.nfc), None) if tag else None
        return dict(account.record) if account else None
