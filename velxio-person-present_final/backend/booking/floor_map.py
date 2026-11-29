"""The data behind the University Map page: every room with its place on the floor plan and what is
going on in it right now.

  free      no reservation is running
  reserved  a reservation is running (the map shows its start and end)
  ghost     a running reservation that the ghost loop has marked: nobody seems to be there. The map
            also shows when the room becomes free: at the end of the reservation, or when the ghost
            loop cancels it, whichever comes first (it does not cancel if somebody arrives).

The floor plan itself (where each room is drawn, and which room is the Lost and Found room) comes
from seed.json, so a database does not need to know about it. floor_plan() is that part alone,
without anything about reservations.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from .clock import iso
from .config import Config
from .model import Room
from .storage.base import Storage

ROOM_WIDTH = 190  # size and distance of rooms that are not on the plan: they are placed in rows below it
ROOM_HEIGHT = 120
GAP = 25
MARGIN = 10
PER_ROW = 3


class FloorMapService:
    def __init__(self, storage: Storage, config: Config, layout: Optional[dict] = None,
                 lost_and_found_room: Optional[str] = None) -> None:
        layout = layout or {}
        self.storage = storage
        self.config = config
        self._lost_and_found_room = lost_and_found_room
        self._positions: Dict[str, dict] = dict(layout.get("rooms") or {})
        self._corridors: List[dict] = list(layout.get("corridors") or [])
        self._width = float(layout.get("width") or 0)
        self._height = float(layout.get("height") or 0)

    def _places(self, rooms: List[Room]) -> Tuple[Dict[str, dict], float, float]:
        places = {r.id: dict(self._positions[r.id]) for r in rooms if r.id in self._positions}
        loose = [r for r in rooms if r.id not in places]
        width, height = self._width, self._height
        for p in list(places.values()) + self._corridors:
            width = max(width, p["x"] + p["w"] + MARGIN)
            height = max(height, p["y"] + p["h"] + MARGIN)
        top = max([p["y"] + p["h"] for p in places.values()] + [0]) + (GAP if places else MARGIN)
        for index, room in enumerate(loose):
            column, row = index % PER_ROW, index // PER_ROW
            place = {"x": MARGIN + column * (ROOM_WIDTH + GAP), "y": top + row * (ROOM_HEIGHT + GAP), "w": ROOM_WIDTH, "h": ROOM_HEIGHT}
            places[room.id] = place
            width = max(width, place["x"] + place["w"] + MARGIN)
            height = max(height, place["y"] + place["h"] + MARGIN)
        return places, width, height

    def floor_plan(self) -> dict:
        """The rooms and where they are drawn, and the Lost and Found room (None when it is not set or
        is not a room). Nothing about reservations, so it can be shown to anybody."""
        rooms = [r for r in self.storage.list_resources() if isinstance(r, Room)]
        places, width, height = self._places(rooms)
        lost_and_found = self._lost_and_found_room if any(r.id == self._lost_and_found_room for r in rooms) else None
        return {
            "width": width,
            "height": height,
            "corridors": self._corridors,
            "rooms": [{"id": r.id, "name": r.name, **places[r.id]} for r in rooms],
            "lostAndFoundRoom": lost_and_found,
        }

    def describe(self, now: int) -> dict:
        rooms = [r for r in self.storage.list_resources() if isinstance(r, Room)]
        places, width, height = self._places(rooms)
        cancel_ms = self.config.ghost_cancel_minutes * 60000
        described = []
        for room in rooms:
            current = next((r for r in self.storage.active_reservations(room.id) if r.is_in_progress(now)), None)
            entry = {"id": room.id, "name": room.name, "capacity": room.number_of_seats, **places[room.id],
                     "status": "free", "start": None, "end": None, "freeAt": None}
            if current is not None:
                entry["status"] = "ghost" if current.ghost_reservation else "reserved"
                entry["start"] = iso(current.date_n_time_start)
                entry["end"] = iso(current.date_n_time_end)
                if current.ghost_reservation:
                    cancel_at = (current.when_marked_as_ghost_reservation or now) + cancel_ms
                    entry["freeAt"] = iso(min(current.date_n_time_end, cancel_at))
            described.append(entry)
        return {"now": iso(now), "width": width, "height": height, "corridors": self._corridors, "rooms": described}
