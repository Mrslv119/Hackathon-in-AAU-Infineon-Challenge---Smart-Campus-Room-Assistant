"""Request_reservation_service: request_reservation, is_valid and cancel_reservation.
The checks run in the order of the "Reservation scenario": valid times, opening hours,
duration, availability, not already reserved, number of seats; then the reservation is created."""
from __future__ import annotations

from typing import Callable, Optional

from ..clock import SystemClock
from ..config import Config
from ..errors import ServiceError
from ..model import ACTIVE, CANCELLED, CANCELLED_GHOST, Caller, Reservation
from ..opening_hours import OpeningHoursService
from ..storage.base import Storage

PAST_TOLERANCE_MS = 60 * 1000  # a booking may start in the current minute


class RequestReservationService:
    def __init__(self, storage: Storage, opening_hours: OpeningHoursService, clock: SystemClock, config: Config,
                 on_change: Callable[[Reservation], None] = lambda reservation: None) -> None:
        self.storage = storage
        self.opening_hours = opening_hours
        self.clock = clock
        self.config = config
        self.on_change = on_change

    @staticmethod
    def is_valid(start: Optional[int], end: Optional[int]) -> bool:
        """is_valid(date_n_time_start, date_n_time_end): the start is before the end."""
        return start is not None and end is not None and start < end

    def request_reservation(self, caller: Caller, resource_id: str, start: Optional[int], end: Optional[int], seats: Optional[int] = None) -> Reservation:
        resource = self.storage.get_resource(resource_id)
        if resource is None:
            raise ServiceError(404, "unknown_resource", "This room does not exist.")
        if not self.is_valid(start, end):
            raise ServiceError(400, "invalid_times", "Time till must be later than time from.")
        assert start is not None and end is not None
        if start < self.clock.now() - PAST_TOLERANCE_MS:
            raise ServiceError(400, "in_the_past", "The start time is in the past.")
        if not self.opening_hours.is_open(resource, start, end):
            raise ServiceError(400, "closed", f"Rooms can only be reserved between {self.config.open_time} and {self.config.close_time}.")
        if not self.opening_hours.is_valid_duration(start, end):
            hours = self.config.max_reservation_minutes / 60
            raise ServiceError(400, "too_long", f"Maximum reservation duration is {hours:g} hours.")
        if not resource.is_available():
            raise ServiceError(409, "unavailable", "This resource is currently not available.")
        if self.storage.active_reservations(resource.id, start, end):
            raise ServiceError(409, "reserved", "This time was just reserved by someone else. Please select another available interval.")
        if not resource.is_valid_num_of_seats(seats):
            raise ServiceError(400, "seats", "This room does not have enough seats.")

        reservation = Reservation(
            id=self.storage.next_id("RES"),
            requester_id=caller.id,
            resource_id=resource.id,
            date_n_time_start=start,
            date_n_time_end=end,
            seats=seats,
            created_at=self.clock.now(),
        )  # ghost_reservation starts as False
        self.storage.add_reservation(reservation)
        self.on_change(reservation)
        return reservation

    def cancel_reservation(self, caller: Caller, resource_id: str, reservation_id: str) -> Reservation:
        """cancel_reservation(Caller, Resource, Reservation): the owner (or staff) cancels."""
        reservation = self.storage.get_reservation(reservation_id)
        if reservation is None or reservation.resource_id != resource_id:
            raise ServiceError(404, "unknown_reservation", "This reservation does not exist.")
        if reservation.requester_id != caller.id and not caller.is_staff:
            raise ServiceError(403, "not_yours", "You can only cancel your own reservations.")
        if reservation.status != ACTIVE:
            raise ServiceError(409, "not_active", "This reservation is no longer active.")
        self.remove_reservation(reservation, CANCELLED)
        return reservation

    def dismiss_reservation(self, caller: Caller, reservation_id: str) -> Reservation:
        """The owner deletes a cancelled reservation (also one cancelled as a ghost) from their list;
        the record is kept."""
        reservation = self.storage.get_reservation(reservation_id)
        if reservation is None:
            raise ServiceError(404, "unknown_reservation", "This reservation does not exist.")
        if reservation.requester_id != caller.id:
            raise ServiceError(403, "not_yours", "You can only remove your own reservations.")
        if reservation.status not in (CANCELLED, CANCELLED_GHOST):
            raise ServiceError(409, "not_cancelled", "Only a cancelled reservation can be removed from the list.")
        reservation.dismissed = True
        self.storage.save_reservation(reservation)
        return reservation

    def remove_reservation(self, reservation: Reservation, status: str) -> None:
        """remove_reservation(Reservation): frees the time (a reservation that is not active blocks
        nothing) and keeps the record."""
        reservation.status = status
        reservation.cancelled_at = self.clock.now()
        self.storage.save_reservation(reservation)
        self.on_change(reservation)
