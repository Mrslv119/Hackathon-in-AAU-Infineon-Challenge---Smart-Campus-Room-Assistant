from __future__ import annotations

import math
import os
from dataclasses import dataclass
from typing import Mapping, Optional

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _num(value: Optional[str], fallback: float) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return fallback
    return number if math.isfinite(number) else fallback


@dataclass
class Config:
    port: int = 8080
    host: str = "127.0.0.1"  # not HOST: many shells set that to the machine name
    device_token: str = ""

    # Where the data lives. "json" is a single file; a "postgres" storage can be added (see README).
    storage: str = "json"
    data_file: str = os.path.join(BACKEND_DIR, "data", "state.json")
    database_url: str = ""  # reserved for the future PostgreSQL storage
    seed_file: str = os.path.join(BACKEND_DIR, "seed.json")

    # Opening_hours_service stand-in: from 7 am till midnight ("00:00" closes at the end of the day),
    # no more than 4 hours.
    open_time: str = "07:00"
    close_time: str = "00:00"
    max_reservation_minutes: float = 240

    # Ghost reservation rules (the loop in the diagram), in two steps:
    # 1. more than ghost_window_minutes after the start, an average presence below occupancy_threshold
    #    over the last ghost_window_minutes marks the reservation as a ghost;
    # 2. ghost_cancel_minutes later, an average presence below cancel_threshold over those minutes cancels it.
    ghost_window_minutes: float = 15
    occupancy_threshold: float = 0.4
    ghost_cancel_minutes: float = 5
    cancel_threshold: float = 0.1
    min_detections: int = 3  # fewer samples than this prove nothing
    loop_seconds: float = 15

    session_hours: float = 12
    device_online_ms: float = 5000
    login_attempts: int = 5  # failed logins per account per 5 minutes


def load_config(env: Optional[Mapping[str, str]] = None) -> Config:
    """Settings come from environment variables, so the 15-minute rules can be shortened for demos
    (for example GHOST_WINDOW_MINUTES=0.5 GHOST_CANCEL_MINUTES=0.5 LOOP_SECONDS=2)."""
    env = os.environ if env is None else env
    defaults = Config()
    return Config(
        port=int(_num(env.get("PORT"), defaults.port)),
        host=env.get("BIND_HOST") or defaults.host,
        device_token=env.get("DEVICE_TOKEN") or "",
        storage=(env.get("STORAGE") or defaults.storage).strip().lower(),
        data_file=env.get("DATA_FILE") or defaults.data_file,
        database_url=env.get("DATABASE_URL") or "",
        seed_file=env.get("SEED_FILE") or defaults.seed_file,
        open_time=env.get("OPEN_TIME") or defaults.open_time,
        close_time=env.get("CLOSE_TIME") or defaults.close_time,
        max_reservation_minutes=_num(env.get("MAX_RESERVATION_MINUTES"), defaults.max_reservation_minutes),
        ghost_window_minutes=_num(env.get("GHOST_WINDOW_MINUTES"), defaults.ghost_window_minutes),
        occupancy_threshold=_num(env.get("OCCUPANCY_THRESHOLD"), defaults.occupancy_threshold),
        ghost_cancel_minutes=_num(env.get("GHOST_CANCEL_MINUTES"), defaults.ghost_cancel_minutes),
        cancel_threshold=_num(env.get("CANCEL_THRESHOLD"), defaults.cancel_threshold),
        min_detections=int(_num(env.get("MIN_DETECTIONS"), defaults.min_detections)),
        loop_seconds=_num(env.get("LOOP_SECONDS"), defaults.loop_seconds),
        session_hours=_num(env.get("SESSION_HOURS"), defaults.session_hours),
        device_online_ms=_num(env.get("DEVICE_ONLINE_MS"), defaults.device_online_ms),
        login_attempts=int(_num(env.get("LOGIN_ATTEMPTS"), defaults.login_attempts)),
    )
