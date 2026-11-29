"""The boards with presence sensors. The backend only tells a board to start or stop; while it
runs the board reports one measurement per second (present or not, a step number and the time
since the start). Every board stands in one room; the reports become detections of that room.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional

from .clock import SystemClock
from .config import Config
from .model import Board, Detection, Resource
from .storage.base import Storage


@dataclass
class BoardState:
    """What is only true right now and is not saved: the order the board was given, and when it was last heard."""

    running: bool = False  # what the board is told to do
    last_seen_at: int = 0
    last_measurement: Optional[dict] = None  # {step, tMs, present, at}


class SensorBoards:
    def __init__(self, storage: Storage, clock: SystemClock, config: Config, ghost_room_service: "object") -> None:
        self.storage = storage
        self.clock = clock
        self.config = config
        self.ghost_room_service = ghost_room_service
        self._states: Dict[str, BoardState] = {}

    def state(self, board_id: str) -> BoardState:
        if board_id not in self._states:
            self._states[board_id] = BoardState()
        return self._states[board_id]

    def boards_of_room(self, room_id: str) -> List[Board]:
        return [b for b in self.storage.list_boards() if b.room_id == room_id]

    def has_sensor(self, room_id: str) -> bool:
        return any(b.room_id == room_id for b in self.storage.list_boards())

    def apply_run(self, board: Board, run: bool) -> bool:
        """Tell the board to run or not. Every start begins a new run (epoch)."""
        state = self.state(board.id)
        if run == state.running:
            return False
        state.running = run
        if run:
            board.epoch += 1
            state.last_measurement = None
            self.storage.save_board(board)
        return True

    # turn_on_board(Room) / turn_off_the_board(Room) from the diagram.
    def turn_on_board(self, room: Resource) -> None:
        for board in self.boards_of_room(room.id):
            if board.override != "off":
                self.apply_run(board, True)

    def turn_off_board(self, room: Resource) -> None:
        for board in self.boards_of_room(room.id):
            if board.override != "on":
                self.apply_run(board, False)

    def set_override(self, board: Board, override: str) -> None:
        board.override = override
        if override == "on":
            self.apply_run(board, True)
        if override == "off":
            self.apply_run(board, False)
        self.storage.save_board(board)

    def command_for(self, device_id: str) -> dict:
        """What the board asks about: should it run, and which run is this?"""
        board = self.storage.get_board(device_id)
        state = self.state(device_id)
        state.last_seen_at = self.clock.now()
        return {"run": state.running, "epoch": board.epoch}

    def record_measurement(self, device_id: str, measurement: dict) -> dict:
        """A measurement from the board: {epoch, step, t_ms, present}. Becomes a Detection of the room."""
        board = self.storage.get_board(device_id)
        state = self.state(device_id)
        now = self.clock.now()
        state.last_seen_at = now
        room = self.storage.get_resource(board.room_id) if board.room_id else None
        accepted = room is not None and state.running and measurement["epoch"] == board.epoch
        if accepted:
            state.last_measurement = {"step": measurement["step"], "tMs": measurement["t_ms"], "present": measurement["present"], "at": now}
            self.ghost_room_service.detection_inside_room(Detection(1 if measurement["present"] else 0, now), room)
        return {"run": state.running, "epoch": board.epoch, "accepted": accepted}

    def describe(self, board: Board) -> dict:
        now = self.clock.now()
        state = self.state(board.id)
        room = self.storage.get_resource(board.room_id) if board.room_id else None
        window_ms = self.config.ghost_window_minutes * 60000
        samples, average = self.storage.detection_average(room.id, now - window_ms, now) if room else (0, None)
        return {
            "id": board.id,
            "roomId": board.room_id,
            "running": state.running,
            "epoch": board.epoch,
            "override": board.override,
            "online": state.last_seen_at > 0 and now - state.last_seen_at <= self.config.device_online_ms,
            "lastSeenMsAgo": now - state.last_seen_at if state.last_seen_at else None,
            "lastMeasurement": state.last_measurement,
            "windowAverage": average,
            "windowSamples": samples,
        }
