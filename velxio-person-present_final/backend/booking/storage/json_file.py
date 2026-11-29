"""Storage in one JSON file: everything lives in memory and is written to the file shortly after
every change, so it survives a restart. Detections (the sensor samples) are deliberately not saved:
only the last minutes matter.

The file has the same layout as the one written by the earlier Node.js version of the backend,
so an existing data/state.json keeps working.
"""
from __future__ import annotations

import json
import os
import secrets
import threading
import time
from contextlib import contextmanager
from typing import Dict, Iterator, List, Optional, Tuple

from ..model import (
    ACTIVE, Board, Caller, Detection, Equipment, LostItem, LostItemRequest, Reservation, Resource, Room,
)
from .base import Storage

DETECTION_KEEP_MS = 2 * 60 * 60 * 1000
SAVE_DELAY_SECONDS = 0.2
_BASE36 = "0123456789abcdefghijklmnopqrstuvwxyz"


def _base36(number: int) -> str:
    digits = ""
    while True:
        number, rest = divmod(number, 36)
        digits = _BASE36[rest] + digits
        if number == 0:
            return digits


# ---- entity <-> JSON (camelCase, as in the Node.js version) ----

def _caller_to_json(c: Caller) -> dict:
    return {"id": c.id, "name": c.name, "email": c.email, "role": c.role, "matrikelnummer": c.matrikelnummer}


def _caller_from_json(d: dict) -> Caller:
    return Caller(id=d["id"], name=d["name"], email=d.get("email") or "", role="staff" if d.get("role") == "staff" else "student",
                  matrikelnummer=d.get("matrikelnummer"))


def _resource_to_json(r: Resource) -> dict:
    data = {"type": r.kind, "id": r.id, "name": r.name, "staffMembers": list(r.staff_members), "inService": r.in_service}
    if isinstance(r, Room):
        data["numberOfSeats"] = r.number_of_seats
    if isinstance(r, Equipment):
        data["inventoryNumber"] = r.inventory_number
    return data


def _resource_from_json(d: dict) -> Resource:
    in_service = d.get("inService", True)
    if d.get("type") == "room":
        return Room(d["id"], d["numberOfSeats"], d.get("name"), d.get("staffMembers"), in_service)
    return Equipment(d["id"], d.get("inventoryNumber"), d.get("name"), d.get("staffMembers"), in_service)


def _reservation_to_json(r: Reservation) -> dict:
    return {
        "id": r.id, "requesterId": r.requester_id, "resourceId": r.resource_id,
        "dateNTimeStart": r.date_n_time_start, "dateNTimeEnd": r.date_n_time_end, "seats": r.seats, "createdAt": r.created_at,
        "ghostReservation": r.ghost_reservation, "whenMarkedAsGhostReservation": r.when_marked_as_ghost_reservation,
        "monitorFrom": r.monitor_from, "status": r.status, "cancelledAt": r.cancelled_at, "dismissed": r.dismissed,
    }


def _reservation_from_json(d: dict) -> Reservation:
    return Reservation(
        id=d["id"], requester_id=d["requesterId"], resource_id=d["resourceId"],
        date_n_time_start=d["dateNTimeStart"], date_n_time_end=d["dateNTimeEnd"], seats=d.get("seats"), created_at=d.get("createdAt") or 0,
        ghost_reservation=bool(d.get("ghostReservation")), when_marked_as_ghost_reservation=d.get("whenMarkedAsGhostReservation"),
        monitor_from=d.get("monitorFrom"), status=d.get("status") or ACTIVE, cancelled_at=d.get("cancelledAt"),
        dismissed=bool(d.get("dismissed")),
    )


def _item_to_json(i: LostItem) -> dict:
    return {
        "id": i.id, "name": i.name, "founderId": i.founder_id, "staffMembers": list(i.staff_members), "receiverId": i.receiver_id,
        "whereWasFound": i.where_was_found, "dateOfFound": i.date_of_found, "timeOfFound": i.time_of_found,
        "dateOfReturn": i.date_of_return, "correspondingRequestId": i.corresponding_request_id, "status": i.status,
        "description": i.description, "createdAt": i.created_at,
    }


def _item_from_json(d: dict) -> LostItem:
    return LostItem(
        id=d["id"], name=d["name"], founder_id=d["founderId"], where_was_found=d["whereWasFound"], date_of_found=d["dateOfFound"],
        description=d["description"], time_of_found=d.get("timeOfFound"), staff_members=list(d.get("staffMembers") or []),
        receiver_id=d.get("receiverId"), date_of_return=d.get("dateOfReturn"), corresponding_request_id=d.get("correspondingRequestId"),
        status=d.get("status") or "Lost", created_at=d.get("createdAt") or 0,
    )


def _request_to_json(q: LostItemRequest) -> dict:
    return {
        "id": q.id, "name": q.name, "requesterId": q.requester_id, "whereWasLost": q.where_was_lost, "dateOfLoss": q.date_of_loss,
        "timeOfLoss": q.time_of_loss, "description": q.description, "lostItemId": q.lost_item_id, "createdAt": q.created_at,
        "status": q.status, "dismissed": q.dismissed,
    }


def _request_from_json(d: dict) -> LostItemRequest:
    return LostItemRequest(
        id=d["id"], name=d["name"], requester_id=d["requesterId"], where_was_lost=d["whereWasLost"], date_of_loss=d["dateOfLoss"],
        description=d["description"], time_of_loss=d.get("timeOfLoss"), lost_item_id=d.get("lostItemId"), created_at=d.get("createdAt") or 0,
        status=d.get("status") or "open", dismissed=bool(d.get("dismissed")),
    )


class JsonFileStorage(Storage):
    def __init__(self, file: Optional[str]) -> None:
        self._file = file
        self._lock = threading.RLock()
        self._timer: Optional[threading.Timer] = None
        self._counter = 0
        self._callers: Dict[str, Caller] = {}
        self._resources: Dict[str, Resource] = {}
        self._reservations: Dict[str, Reservation] = {}
        self._items: Dict[str, LostItem] = {}
        self._requests: Dict[str, LostItemRequest] = {}
        self._boards: Dict[str, Board] = {}
        self._detections: Dict[str, List[Detection]] = {}
        self._load()

    # ---- lifecycle ----

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._lock:
            yield
        # (no rollback in a file: whatever was changed stays changed, and is written out soon)

    def close(self) -> None:
        self.save_now()

    def _load(self) -> None:
        if not self._file or not os.path.exists(self._file):
            return
        try:
            with open(self._file, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            self._counter = int(data.get("counter") or 0)
            for c in data.get("callers") or []:
                caller = _caller_from_json(c)
                self._callers[caller.id] = caller
            for r in data.get("resources") or []:
                resource = _resource_from_json(r)
                self._resources[resource.id] = resource
            for r in data.get("reservations") or []:
                reservation = _reservation_from_json(r)
                self._reservations[reservation.id] = reservation
            for i in data.get("lostItems") or []:
                item = _item_from_json(i)
                self._items[item.id] = item
            for q in data.get("lostItemRequests") or []:
                request = _request_from_json(q)
                self._requests[request.id] = request
            for b in data.get("boards") or []:
                self._boards[b["id"]] = Board(id=b["id"], room_id=b.get("roomId"), epoch=int(b.get("epoch") or 0), override=b.get("override") or "auto")
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise RuntimeError(f"Cannot read {self._file}: {error}. Fix or delete it to start again from the seed data.") from error

    def ensure_seed(self, seed: dict, campus_records: List[Dict]) -> None:
        with self._lock:
            fresh = not self._resources
            for record in campus_records:
                if record["id"] not in self._callers:
                    self.upsert_caller(record)
            if fresh:
                for r in seed.get("rooms") or []:
                    self._resources[r["id"]] = Room(r["id"], r["capacity"], r.get("name"), r.get("staff"))
                for e in seed.get("equipment") or []:
                    self._resources[e["id"]] = Equipment(e["id"], e.get("inventoryNumber"), e.get("name"), e.get("staff"))
            for board_id, room_id in (seed.get("boards") or {}).items():
                if board_id not in self._boards:
                    self._boards[board_id] = Board(id=board_id, room_id=room_id)
            self._schedule_save()

    def next_id(self, prefix: str) -> str:
        with self._lock:
            self._counter += 1
            counter = self._counter
        return f"{prefix}-{_base36(int(time.time() * 1000))}{_base36(counter)}{secrets.token_hex(2)}"

    # ---- saving ----

    def _schedule_save(self) -> None:
        if not self._file:
            return
        with self._lock:
            if self._timer is not None:
                return
            self._timer = threading.Timer(SAVE_DELAY_SECONDS, self.save_now)
            self._timer.daemon = True
            self._timer.start()

    def save_now(self) -> None:
        if not self._file:
            return
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            state = {
                "version": 1,
                "callers": [_caller_to_json(c) for c in self._callers.values()],
                "resources": [_resource_to_json(r) for r in self._resources.values()],
                "reservations": [_reservation_to_json(r) for r in self._reservations.values()],
                "lostItems": [_item_to_json(i) for i in self._items.values()],
                "lostItemRequests": [_request_to_json(q) for q in self._requests.values()],
                "boards": [{"id": b.id, "roomId": b.room_id, "epoch": b.epoch, "override": b.override} for b in self._boards.values()],
                "counter": self._counter,
            }
            folder = os.path.dirname(self._file)
            if folder:
                os.makedirs(folder, exist_ok=True)
            temporary = self._file + ".tmp"
            with open(temporary, "w", encoding="utf-8") as handle:
                json.dump(state, handle, indent=2)
            os.replace(temporary, self._file)

    # ---- callers ----

    def get_caller(self, caller_id: str) -> Optional[Caller]:
        return self._callers.get(caller_id)

    def upsert_caller(self, record: Dict) -> Caller:
        existing = self._callers.get(record["id"])
        if existing is not None:
            existing.name = record["name"]
            existing.email = record.get("email") or ""
            existing.role = record.get("role") or "student"
            existing.matrikelnummer = record.get("matrikelnummer")
            caller = existing
        else:
            caller = _caller_from_json(record)
        self._callers[caller.id] = caller
        self._schedule_save()
        return caller

    # ---- resources ----

    def list_resources(self) -> List[Resource]:
        return list(self._resources.values())

    def get_resource(self, resource_id: str) -> Optional[Resource]:
        return self._resources.get(resource_id)

    # ---- reservations ----

    def add_reservation(self, reservation: Reservation) -> None:
        self._reservations[reservation.id] = reservation
        self._schedule_save()

    def save_reservation(self, reservation: Reservation) -> None:
        self._reservations[reservation.id] = reservation
        self._schedule_save()

    def get_reservation(self, reservation_id: str) -> Optional[Reservation]:
        return self._reservations.get(reservation_id)

    def active_reservations(self, resource_id: str, start: Optional[int] = None, end: Optional[int] = None) -> List[Reservation]:
        found = [r for r in self._reservations.values() if r.resource_id == resource_id and r.status == ACTIVE]
        if start is not None and end is not None:
            found = [r for r in found if r.overlaps(start, end)]
        return found

    def reservations_of_caller(self, caller_id: str) -> List[Reservation]:
        return [r for r in self._reservations.values() if r.requester_id == caller_id]

    # ---- detections ----

    def add_detection(self, room_id: str, detection: Detection) -> None:
        log = self._detections.setdefault(room_id, [])
        log.append(detection)
        oldest = detection.date_n_time_detection - DETECTION_KEEP_MS
        drop = 0
        while drop < len(log) and log[drop].date_n_time_detection < oldest:
            drop += 1
        if drop:
            del log[:drop]

    def detection_average(self, room_id: str, start: float, end: float) -> Tuple[int, Optional[float]]:
        total = 0
        samples = 0
        for d in self._detections.get(room_id, ()):
            if start <= d.date_n_time_detection <= end:
                total += d.value
                samples += 1
        return samples, (total / samples if samples else None)

    def latest_detections(self, room_id: str, limit: int) -> List[Detection]:
        return list(self._detections.get(room_id, ()))[-limit:]

    # ---- lost and found ----

    def add_lost_item(self, item: LostItem) -> None:
        self._items[item.id] = item
        self._schedule_save()

    def save_lost_item(self, item: LostItem) -> None:
        self._items[item.id] = item
        self._schedule_save()

    def get_lost_item(self, item_id: str) -> Optional[LostItem]:
        return self._items.get(item_id)

    def list_lost_items(self) -> List[LostItem]:
        return list(self._items.values())

    def add_lost_item_request(self, request: LostItemRequest) -> None:
        self._requests[request.id] = request
        self._schedule_save()

    def save_lost_item_request(self, request: LostItemRequest) -> None:
        self._requests[request.id] = request
        self._schedule_save()

    def get_lost_item_request(self, request_id: str) -> Optional[LostItemRequest]:
        return self._requests.get(request_id)

    def list_lost_item_requests(self) -> List[LostItemRequest]:
        return list(self._requests.values())

    def lost_item_requests_of_caller(self, caller_id: str) -> List[LostItemRequest]:
        return [q for q in self._requests.values() if q.requester_id == caller_id]

    # ---- sensor boards ----

    def get_board(self, board_id: str) -> Board:
        board = self._boards.get(board_id)
        if board is None:
            board = Board(id=board_id)
            self._boards[board_id] = board
            self._schedule_save()
        return board

    def save_board(self, board: Board) -> None:
        self._boards[board.id] = board
        self._schedule_save()

    def list_boards(self) -> List[Board]:
        return list(self._boards.values())
