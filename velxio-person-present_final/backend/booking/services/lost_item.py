"""Report_lost_item_service: report_lost_item, request_lost_item and lost_item_return,
as in the three lost-and-found scenarios."""
from __future__ import annotations

import re
from typing import Optional

from ..clock import SystemClock
from ..errors import ServiceError
from ..model import REQUEST_CANCELLED, RETURNED, Caller, LostItem, LostItemRequest
from ..storage.base import Storage

_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _check_text(description: object) -> str:
    text = description.strip() if isinstance(description, str) else ""
    if not text:
        raise ServiceError(400, "description", "Please describe the item.")
    if len(text) > 500:
        raise ServiceError(400, "description", "The description is too long (500 characters at most).")
    return text


def _check_date(date: object, label: str) -> str:
    from datetime import date as _date

    if isinstance(date, str) and _DATE.match(date):
        try:
            _date(int(date[0:4]), int(date[5:7]), int(date[8:10]))
            return date
        except ValueError:
            pass
    raise ServiceError(400, "date", f"Please enter a valid {label}.")


def _check_time(time: object, label: str) -> Optional[str]:
    """The time of day is optional (HH:MM); when given it must be valid."""
    if time is None or time == "":
        return None
    if not isinstance(time, str) or not _TIME.match(time):
        raise ServiceError(400, "time", f"Please enter a valid {label}.")
    return time


class ReportLostItemService:
    def __init__(self, storage: Storage, clock: SystemClock) -> None:
        self.storage = storage
        self.clock = clock

    def _room(self, room_id: str):
        room = self.storage.get_resource(room_id)
        if room is None:
            raise ServiceError(404, "unknown_room", "This room does not exist.")
        return room

    def report_lost_item(self, caller: Caller, room_id: str, date_of_found: object, description: object, time_of_found: object = None) -> LostItem:
        """report_lost_item(Caller_who_found, Room_where_found, date_of_found, description); the time of day is extra."""
        room = self._room(room_id)
        item = LostItem(
            id=self.storage.next_id("LOST"),
            name=f"Found in {room.id}",
            founder_id=caller.id,
            staff_members=list(room.staff_members),  # the staff supervising the room look after the item
            where_was_found=room.id,
            date_of_found=_check_date(date_of_found, "date of finding"),
            time_of_found=_check_time(time_of_found, "time of finding"),
            description=_check_text(description),
            created_at=self.clock.now(),
        )  # status Lost; receiver and date of return stay empty
        self.storage.add_lost_item(item)
        return item

    def request_lost_item(self, caller: Caller, room_id: str, date_of_loss: object, description: object, time_of_loss: object = None) -> LostItemRequest:
        """request_lost_item(Caller_who_lost, Room_where_lost, date_of_loss, lost_item_description); the time of day is extra."""
        room = self._room(room_id)
        request = LostItemRequest(
            id=self.storage.next_id("REQ"),
            name=f"Lost in {room.id}",
            requester_id=caller.id,
            where_was_lost=room.id,
            date_of_loss=_check_date(date_of_loss, "date of loss"),
            time_of_loss=_check_time(time_of_loss, "time of loss"),
            description=_check_text(description),
            created_at=self.clock.now(),
        )
        self.storage.add_lost_item_request(request)
        return request

    def cancel_lost_item_request(self, caller: Caller, request_id: str) -> LostItemRequest:
        """The requester withdraws a request that has not been answered yet."""
        request = self.storage.get_lost_item_request(request_id)
        if request is None:
            raise ServiceError(404, "unknown_request", "This lost item request does not exist.")
        if request.requester_id != caller.id:
            raise ServiceError(403, "not_yours", "You can only cancel your own requests.")
        if request.status == REQUEST_CANCELLED:
            raise ServiceError(409, "already_cancelled", "This request was already cancelled.")
        if request.is_found:
            raise ServiceError(409, "already_found", "This item was already found, so the request cannot be cancelled.")
        request.status = REQUEST_CANCELLED
        self.storage.save_lost_item_request(request)
        return request

    def dismiss_lost_item_request(self, caller: Caller, request_id: str) -> LostItemRequest:
        """The requester deletes a cancelled request from their list; the record is kept."""
        request = self.storage.get_lost_item_request(request_id)
        if request is None:
            raise ServiceError(404, "unknown_request", "This lost item request does not exist.")
        if request.requester_id != caller.id:
            raise ServiceError(403, "not_yours", "You can only remove your own requests.")
        if request.status != REQUEST_CANCELLED:
            raise ServiceError(409, "not_cancelled", "Only a cancelled request can be removed from the list.")
        request.dismissed = True
        self.storage.save_lost_item_request(request)
        return request

    def lost_item_return(self, acting_caller: Caller, lost_item_id: str, request_id: Optional[str] = None, receiver_id: Optional[str] = None) -> LostItem:
        """lost_item_return(Caller_received, Lost_item, date_n_time_of_return): done by staff."""
        if not acting_caller.is_staff:
            raise ServiceError(403, "staff_only", "Only staff can record the return of a lost item.")
        item = self.storage.get_lost_item(lost_item_id)
        if item is None:
            raise ServiceError(404, "unknown_item", "This lost item does not exist.")
        if item.status == RETURNED:
            raise ServiceError(409, "already_returned", "This item was already returned.")

        request = None
        if request_id:
            request = self.storage.get_lost_item_request(request_id)
            if request is None:
                raise ServiceError(404, "unknown_request", "This lost item request does not exist.")
            if request.status == REQUEST_CANCELLED:
                raise ServiceError(409, "request_cancelled", "This request was cancelled.")
            if request.lost_item_id:
                raise ServiceError(409, "request_closed", "This request was already fulfilled.")
            if receiver_id and receiver_id != request.requester_id:
                raise ServiceError(400, "receiver", "The receiver must be the person who made the request.")
        receiver = self.storage.get_caller(receiver_id or (request.requester_id if request else ""))
        if receiver is None:
            raise ServiceError(400, "receiver", "Say who receives the item (receiverId or requestId).")

        item.receiver_id = receiver.id
        item.date_of_return = self.clock.now()
        item.corresponding_request_id = request.id if request else None
        item.status = RETURNED
        self.storage.save_lost_item(item)
        if request:
            request.lost_item_id = item.id
            self.storage.save_lost_item_request(request)
        if not self.is_consistent(item):
            raise ServiceError(500, "inconsistent", "The return record is inconsistent.")
        return item

    def is_consistent(self, item: LostItem) -> bool:
        """"check if corresponding Lost_item and Lost_item_request are updated properly"."""
        stored = self.storage.get_lost_item(item.id) or item
        if stored.status != RETURNED or not stored.receiver_id or not stored.date_of_return:
            return False
        if not stored.corresponding_request_id:
            return True
        request = self.storage.get_lost_item_request(stored.corresponding_request_id)
        return request is not None and request.lost_item_id == stored.id and request.requester_id == stored.receiver_id
