"""The storage interface: everything the services need from a database, and nothing more.

How to keep this PostgreSQL-ready
---------------------------------
* The services never keep a list of entities and never rely on an object they got from the storage
  being "live". After changing an entity they hand it back with a save_*() call. (A JSON-file
  storage happens to return live objects, a database storage returns fresh copies. The tests run
  against both kinds, see tests/helpers.py: DetachedJsonStorage.)
* Everything that is a query in SQL is a method here (active reservations of a resource, the
  average of detections in a period, ...), so a database can answer it with a WHERE clause.
* transaction() is the unit of work: the web server wraps every request, and every turn of the
  ghost loop, in one transaction. A database storage commits at the end and rolls back on an error.
  The JSON storage uses it as a lock.
* Times are integer milliseconds since 1970 (a BIGINT, or convert to timestamptz in the storage).

To add PostgreSQL: write a class that implements Storage (see postgres_schema.sql for a draft of
the tables), register it in storage/__init__.py, and run the shared tests in tests/test_storage.py
and the API tests against it.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ContextManager, Dict, List, Optional, Tuple

from ..model import Board, Caller, Detection, LostItem, LostItemRequest, Reservation, Resource


class Storage(ABC):
    # ---- lifecycle ----

    @abstractmethod
    def transaction(self) -> ContextManager[None]:
        """Unit of work. Nested use is allowed (the outermost one commits)."""

    @abstractmethod
    def close(self) -> None:
        """Write out everything that is pending and release the resources."""

    @abstractmethod
    def ensure_seed(self, seed: dict, campus_records: List[Dict]) -> None:
        """Make sure the demo data exists. An empty storage gets the rooms, equipment and boards of the
        seed; whatever the storage holds, callers of the campus system that are missing are added and
        boards of the seed that are missing are added. Existing data is never overwritten."""

    @abstractmethod
    def next_id(self, prefix: str) -> str:
        """A new unique id such as RES-xxxxxx (only letters, digits, '-' and '_')."""

    # ---- callers ----

    @abstractmethod
    def get_caller(self, caller_id: str) -> Optional[Caller]: ...

    @abstractmethod
    def upsert_caller(self, record: Dict) -> Caller:
        """Add the caller, or update name, e-mail, role and matrikelnummer of the existing one."""

    # ---- resources (the catalog of rooms and equipment) ----

    @abstractmethod
    def list_resources(self) -> List[Resource]:
        """Rooms and equipment, in the order they were created."""

    @abstractmethod
    def get_resource(self, resource_id: str) -> Optional[Resource]: ...

    # ---- reservations ----

    @abstractmethod
    def add_reservation(self, reservation: Reservation) -> None: ...

    @abstractmethod
    def save_reservation(self, reservation: Reservation) -> None:
        """Write back a changed reservation (all its fields)."""

    @abstractmethod
    def get_reservation(self, reservation_id: str) -> Optional[Reservation]: ...

    @abstractmethod
    def active_reservations(self, resource_id: str, start: Optional[int] = None, end: Optional[int] = None) -> List[Reservation]:
        """Reservations of the resource with status 'active', in the order they were made. With start and
        end only those that overlap [start, end): date_n_time_start < end and date_n_time_end > start."""

    @abstractmethod
    def reservations_of_caller(self, caller_id: str) -> List[Reservation]:
        """Every reservation of the caller, whatever its status, in the order they were made."""

    # ---- detections of the sensor boards (not kept for long) ----

    @abstractmethod
    def add_detection(self, room_id: str, detection: Detection) -> None:
        """Record a detection. Detections older than two hours may be dropped."""

    @abstractmethod
    def detection_average(self, room_id: str, start: float, end: float) -> Tuple[int, Optional[float]]:
        """(number of detections, their average) with start <= time <= end; the average is None
        when there are none. (SELECT count(*), avg(value) ...)"""

    @abstractmethod
    def latest_detections(self, room_id: str, limit: int) -> List[Detection]:
        """The newest detections of the room, oldest of them first."""

    # ---- lost and found ----

    @abstractmethod
    def add_lost_item(self, item: LostItem) -> None: ...

    @abstractmethod
    def save_lost_item(self, item: LostItem) -> None: ...

    @abstractmethod
    def get_lost_item(self, item_id: str) -> Optional[LostItem]: ...

    @abstractmethod
    def list_lost_items(self) -> List[LostItem]: ...

    @abstractmethod
    def add_lost_item_request(self, request: LostItemRequest) -> None: ...

    @abstractmethod
    def save_lost_item_request(self, request: LostItemRequest) -> None: ...

    @abstractmethod
    def get_lost_item_request(self, request_id: str) -> Optional[LostItemRequest]: ...

    @abstractmethod
    def list_lost_item_requests(self) -> List[LostItemRequest]: ...

    @abstractmethod
    def lost_item_requests_of_caller(self, caller_id: str) -> List[LostItemRequest]:
        """Every lost item request of the caller, whatever its status, in the order they were made."""

    # ---- sensor boards ----

    @abstractmethod
    def get_board(self, board_id: str) -> Board:
        """The board; a board that is not known yet is created (without a room)."""

    @abstractmethod
    def save_board(self, board: Board) -> None: ...

    @abstractmethod
    def list_boards(self) -> List[Board]: ...
