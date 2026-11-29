"""Report_ghost_room_service and the "Loop of detection recordings and Ghost room remove".

While a reservation is in progress in a room with a sensor board:
  * the board is turned on and its detections are added to the room's detections_log;
  * in every loop turn, for each active reservation of that room:
      - over (its end has passed)? Then it is finished (completed).
      - already marked as a ghost? Once more than ghost_cancel_minutes have passed since the mark,
        average the detections of the last ghost_cancel_minutes (all taken after the mark).
        Below cancel_threshold (10 %): the reservation is removed (cancelled_ghost) and the board
        turned off when nothing else is running. Otherwise somebody has come: the mark is lifted
        and monitoring starts over (a new ghost_window_minutes window).
      - more than ghost_window_minutes since its start (or since the mark was lifted)? Average the
        detections of the last ghost_window_minutes (sum of 0s and 1s / number of samples). Below
        occupancy_threshold (40 %): ghost_reservation = True, when_marked_as_ghost_reservation = now.
  The board is turned off when no reservation of its room is in progress any more.
Without enough samples (the board is offline) nothing can be concluded, so nothing changes.
"""
from __future__ import annotations

from typing import Callable

from ..config import Config
from ..model import ACTIVE, CANCELLED_GHOST, COMPLETED, Detection, Resource
from ..sensors import SensorBoards
from ..storage.base import Storage
from .reservation import RequestReservationService


class ReportGhostRoomService:
    def __init__(self, storage: Storage) -> None:
        self.storage = storage

    def detection_inside_room(self, detection: Detection, room: Resource) -> dict:
        """detection_inside_room(Detection, Room): the board's report becomes a record of the room."""
        self.storage.add_detection(room.id, detection)
        return {"ok": True}


class GhostRoomLoop:
    def __init__(self, storage: Storage, boards: SensorBoards, reservations: RequestReservationService, config: Config,
                 log: Callable[[str], None] = lambda message: None) -> None:
        self.storage = storage
        self.boards = boards
        self.reservations = reservations  # for remove_reservation
        self.config = config
        self.log = log

    def sync_boards(self, now: int) -> None:
        """Turn each board on while a reservation of its room is in progress, off otherwise."""
        for room in self.storage.list_resources():
            if not self.boards.has_sensor(room.id):
                continue
            if any(r.is_in_progress(now) for r in self.storage.active_reservations(room.id)):
                self.boards.turn_on_board(room)
            else:
                self.boards.turn_off_board(room)

    def tick(self, now: int) -> None:
        window_ms = self.config.ghost_window_minutes * 60000
        cancel_ms = self.config.ghost_cancel_minutes * 60000

        def percent(average: float) -> str:
            return f"{int(average * 100 + 0.5)} %"

        for resource in self.storage.list_resources():
            sensor = self.boards.has_sensor(resource.id)
            for reservation in self.storage.active_reservations(resource.id):
                if reservation.status != ACTIVE:
                    continue

                if now >= reservation.date_n_time_end:  # over: finished (a ghost mark stays on the record)
                    reservation.status = COMPLETED
                    self.storage.save_reservation(reservation)
                    continue
                if not sensor:  # no board in this room, so nothing can be detected
                    continue

                if reservation.ghost_reservation:
                    if now - reservation.when_marked_as_ghost_reservation <= cancel_ms:
                        continue
                    samples, average = self.storage.detection_average(resource.id, now - cancel_ms, now)
                    if samples < self.config.min_detections:  # the sensor reported too little
                        continue
                    if average < self.config.cancel_threshold:
                        self.reservations.remove_reservation(reservation, CANCELLED_GHOST)
                        self.log(f"Ghost reservation {reservation.id} in {resource.id} removed (average {percent(average)} over {samples} samples)")
                    else:
                        reservation.ghost_reservation = False
                        reservation.when_marked_as_ghost_reservation = None
                        reservation.monitor_from = now
                        self.storage.save_reservation(reservation)
                        self.log(f"Reservation {reservation.id} in {resource.id} is no ghost any more (average {percent(average)} over {samples} samples)")
                    continue

                since = max(reservation.date_n_time_start, reservation.monitor_from or 0)
                if now < reservation.date_n_time_start or now - since <= window_ms:
                    continue

                samples, average = self.storage.detection_average(resource.id, now - window_ms, now)
                if samples < self.config.min_detections:  # the sensor reported too little
                    continue
                if average >= self.config.occupancy_threshold:  # somebody is there
                    continue

                reservation.ghost_reservation = True
                reservation.when_marked_as_ghost_reservation = now
                self.storage.save_reservation(reservation)
                self.log(f"Reservation {reservation.id} in {resource.id} marked as ghost (average {percent(average)} over {samples} samples)")
        self.sync_boards(now)
