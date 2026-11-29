"""Helpers for the tests: a fake clock, a running app on a free port, and a storage that behaves like
a database."""
from __future__ import annotations

import copy
import http.client
import json
import os
import tempfile
import threading
from datetime import datetime
from typing import Dict, Optional

from booking.app import BookingApp
from booking.config import load_config
from booking.http_server import create_server
from booking.storage.json_file import JsonFileStorage


class FakeClock:
    """A clock starting at 10:00 local time on a fixed future day."""

    def __init__(self, start: Optional[int] = None) -> None:
        self.t = start if start is not None else at(10, 0)

    def now(self) -> int:
        return self.t

    def advance(self, ms: int) -> None:
        self.t += ms

    def minutes(self, n: float) -> None:
        self.t += int(n * 60000)


def at(hour: int, minute: int = 0, day: int = 10) -> int:
    return int(datetime(2030, 6, day, hour, minute).timestamp() * 1000)


class DetachedJsonStorage(JsonFileStorage):
    """Acts like a database: every object it hands out is a copy, and a change only counts once it
    has been saved. Running the tests with it finds services that forget a save_*() call, which would
    silently lose data on a real database."""

    def get_caller(self, caller_id):
        return copy.deepcopy(super().get_caller(caller_id))

    def upsert_caller(self, record):
        return copy.deepcopy(super().upsert_caller(record))

    def list_resources(self):
        return copy.deepcopy(super().list_resources())

    def get_resource(self, resource_id):
        return copy.deepcopy(super().get_resource(resource_id))

    def add_reservation(self, reservation):
        super().add_reservation(copy.deepcopy(reservation))

    def save_reservation(self, reservation):
        super().save_reservation(copy.deepcopy(reservation))

    def get_reservation(self, reservation_id):
        return copy.deepcopy(super().get_reservation(reservation_id))

    def active_reservations(self, resource_id, start=None, end=None):
        return copy.deepcopy(super().active_reservations(resource_id, start, end))

    def reservations_of_caller(self, caller_id):
        return copy.deepcopy(super().reservations_of_caller(caller_id))

    def add_detection(self, room_id, detection):
        super().add_detection(room_id, copy.deepcopy(detection))

    def latest_detections(self, room_id, limit):
        return copy.deepcopy(super().latest_detections(room_id, limit))

    def add_lost_item(self, item):
        super().add_lost_item(copy.deepcopy(item))

    def save_lost_item(self, item):
        super().save_lost_item(copy.deepcopy(item))

    def get_lost_item(self, item_id):
        return copy.deepcopy(super().get_lost_item(item_id))

    def list_lost_items(self):
        return copy.deepcopy(super().list_lost_items())

    def add_lost_item_request(self, request):
        super().add_lost_item_request(copy.deepcopy(request))

    def save_lost_item_request(self, request):
        super().save_lost_item_request(copy.deepcopy(request))

    def get_lost_item_request(self, request_id):
        return copy.deepcopy(super().get_lost_item_request(request_id))

    def list_lost_item_requests(self):
        return copy.deepcopy(super().list_lost_item_requests())

    def lost_item_requests_of_caller(self, caller_id):
        return copy.deepcopy(super().lost_item_requests_of_caller(caller_id))

    def get_board(self, board_id):
        return copy.deepcopy(super().get_board(board_id))

    def save_board(self, board):
        super().save_board(copy.deepcopy(board))

    def list_boards(self):
        return copy.deepcopy(super().list_boards())


class Result:
    def __init__(self, status: int, data, headers) -> None:
        self.status = status
        self.data = data
        self.headers = headers


class Running:
    """The app with an HTTP server on a free port, and a client for it."""

    def __init__(self, app: BookingApp, server, file: str, clock: FakeClock) -> None:
        self.app = app
        self.server = server
        self.file = file
        self.clock = clock
        self.config = app.config
        self.base = f"http://127.0.0.1:{server.server_address[1]}"
        self.port = server.server_address[1]
        self._thread = threading.Thread(target=server.serve_forever, daemon=True)
        self._thread.start()
        self._stopped = False

    def call(self, method: str, url: str, body=None, token: Optional[str] = None, headers: Optional[Dict[str, str]] = None) -> Result:
        sent = dict(headers or {})
        data = None
        if body is not None:
            data = body.encode("utf-8") if isinstance(body, str) else json.dumps(body).encode("utf-8")
            sent.setdefault("Content-Type", "application/json")
        if token:
            sent["Authorization"] = f"Bearer {token}"
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            connection.request(method, url, body=data, headers=sent)
            response = connection.getresponse()
            text = response.read().decode("utf-8", errors="replace")  # a font is not text
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = text
            return Result(response.status, parsed, response.headers)
        finally:
            connection.close()

    def login(self, name: str, password: Optional[str] = None) -> str:
        if password is None:
            password = "staff123" if name[0] in "cd" else "student123"
        result = self.call("POST", "/api/login", {"name": name, "password": password})
        if result.status != 200:
            raise AssertionError(f"login {name} failed: {result.data}")
        return result.data["token"]

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        self.server.shutdown()
        self.server.server_close()
        self.app.close()


def start_app(env: Optional[Dict[str, str]] = None, clock: Optional[FakeClock] = None, data_file: Optional[str] = None,
              storage_class=JsonFileStorage) -> Running:
    file = data_file or os.path.join(tempfile.mkdtemp(prefix="booking-test-"), "state.json")
    config = load_config({"DATA_FILE": file, "LOGIN_ATTEMPTS": "5", **(env or {})})
    clock = clock or FakeClock()
    app = BookingApp(config, clock=clock, storage=storage_class(file))
    server = create_server(app, "127.0.0.1", 0)
    return Running(app, server, file, clock)
