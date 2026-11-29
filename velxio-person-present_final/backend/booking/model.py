"""Domain classes from the class diagram. They hold data and rules about themselves only:
no collections of other entities and no storage. Everything that has to be looked up (the active
reservations of a room, the detections of a room, ...) is asked from the Storage.

Times are milliseconds since 1970.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

LOST = "Lost"  # Status of a lost item that is with the staff
RETURNED = "Returned"

OPEN = "open"  # a lost item request nobody has answered yet ("found" is not stored: see LostItemRequest.is_found)
REQUEST_CANCELLED = "cancelled"

ACTIVE = "active"
COMPLETED = "completed"
CANCELLED = "cancelled"
CANCELLED_GHOST = "cancelled_ghost"


@dataclass
class Caller:
    """The person using the system. A Student or a Staff member is a Caller with that role; a
    Staff_member of a resource is a Staff caller listed in the resource's staff_members."""

    id: str
    name: str
    email: str = ""
    role: str = "student"  # student | staff
    matrikelnummer: Optional[str] = None

    @property
    def is_staff(self) -> bool:
        return self.role == "staff"


@dataclass
class Detection:
    """One report of a sensor board: 1 = a person is present, 0 = nobody."""

    value: int
    date_n_time_detection: int

    def __post_init__(self) -> None:
        if self.value not in (0, 1):
            raise ValueError("A detection value is 0 or 1")


@dataclass
class Reservation:
    id: str
    requester_id: str
    resource_id: str
    date_n_time_start: int
    date_n_time_end: int
    seats: Optional[int] = None
    created_at: int = 0
    ghost_reservation: bool = False  # set to True by the ghost room loop
    when_marked_as_ghost_reservation: Optional[int] = None
    monitor_from: Optional[int] = None  # set when a ghost mark is lifted: the next averaging window starts here
    status: str = ACTIVE  # active | completed | cancelled | cancelled_ghost
    cancelled_at: Optional[int] = None
    dismissed: bool = False  # the owner deleted a cancelled reservation from their list

    def overlaps(self, start: float, end: float) -> bool:
        return self.date_n_time_start < end and self.date_n_time_end > start

    def is_in_progress(self, now: float) -> bool:
        return self.status == ACTIVE and self.date_n_time_start <= now < self.date_n_time_end


class Resource:
    """Something that can be reserved: a Room or a piece of Equipment."""

    kind = "resource"

    def __init__(self, id: str, name: Optional[str] = None, staff_members: Optional[List[str]] = None, in_service: bool = True) -> None:
        self.id = id
        self.name = name or id
        self.staff_members = list(staff_members or [])  # caller ids
        self.in_service = in_service

    def is_available(self) -> bool:
        return self.in_service

    def is_valid_num_of_seats(self, seats: Optional[int]) -> bool:
        return seats is None or seats == 1


class Room(Resource):
    kind = "room"

    def __init__(self, id: str, number_of_seats: int, name: Optional[str] = None, staff_members: Optional[List[str]] = None, in_service: bool = True) -> None:
        super().__init__(id, name, staff_members, in_service)
        self.number_of_seats = number_of_seats

    def is_valid_num_of_seats(self, seats: Optional[int]) -> bool:
        return seats is None or (isinstance(seats, int) and 1 <= seats <= self.number_of_seats)


class Equipment(Resource):
    kind = "equipment"

    def __init__(self, id: str, inventory_number: Optional[str] = None, name: Optional[str] = None, staff_members: Optional[List[str]] = None, in_service: bool = True) -> None:
        super().__init__(id, name, staff_members, in_service)
        self.inventory_number = inventory_number


@dataclass
class LostItemRequest:
    id: str
    name: str
    requester_id: str
    where_was_lost: str
    date_of_loss: str
    description: str
    time_of_loss: Optional[str] = None
    lost_item_id: Optional[str] = None  # set when the matching item was given back to the requester
    created_at: int = 0
    status: str = OPEN  # open | cancelled (by the requester)
    dismissed: bool = False  # the requester deleted a cancelled request from their list

    @property
    def is_found(self) -> bool:
        return self.lost_item_id is not None


@dataclass
class LostItem:
    id: str
    name: str
    founder_id: str
    where_was_found: str
    date_of_found: str
    description: str
    time_of_found: Optional[str] = None
    staff_members: List[str] = field(default_factory=list)
    receiver_id: Optional[str] = None
    date_of_return: Optional[int] = None
    corresponding_request_id: Optional[str] = None
    status: str = LOST
    created_at: int = 0


@dataclass
class Board:
    """A sensor board and what is saved about it. Whether it is running right now and when it was
    last heard from are not saved (see sensors.BoardState)."""

    id: str
    room_id: Optional[str] = None
    epoch: int = 0  # number of the current run; grows with every start
    override: str = "auto"  # auto | on | off (manual, for testing)
