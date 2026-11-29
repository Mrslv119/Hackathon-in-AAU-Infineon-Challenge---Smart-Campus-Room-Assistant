"""Wires the services together and exposes them as a JSON API plus the two web pages.

BookingApp.handle() turns a Request into a Response and knows nothing about sockets
(http_server.py connects it to a real server).
"""
from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import sys
import threading
import traceback
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Pattern, Tuple
from urllib.parse import parse_qs

from .campus import CampusSystemService
from .clock import SystemClock, iso, local_date, local_end_hm, local_hm, parse_local
from .config import Config
from .errors import ServiceError
from .floor_map import FloorMapService
from .model import ACTIVE, REQUEST_CANCELLED, Caller, LostItem, LostItemRequest, Reservation, Room
from .opening_hours import OpeningHoursService
from .sensors import SensorBoards
from .services.ghost_room import GhostRoomLoop, ReportGhostRoomService
from .services.login import LogInService
from .services.lost_item import ReportLostItemService
from .services.reservation import RequestReservationService
from .storage import Storage, create_storage

PUBLIC_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "public")
PAGES = {"/": "index.html", "/sensor": "sensor.html"}
FONT_PATH = re.compile(r"^/fonts/([A-Za-z0-9_-]+\.woff2)$")
CSP = "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'"
LOOPBACK = ("127.0.0.1", "::1", "::ffff:127.0.0.1")
MAX_BODY_BYTES = 4096
MAX_MEASUREMENT_BYTES = 2048
_ID = r"([A-Za-z0-9_-]+)"


@dataclass
class Request:
    method: str
    path: str
    query: Dict[str, List[str]] = field(default_factory=dict)
    headers: Dict[str, str] = field(default_factory=dict)  # names in lower case
    body: bytes = b""
    client_ip: str = ""

    def header(self, name: str, default: str = "") -> str:
        return self.headers.get(name.lower(), default)

    def json(self, limit: int = MAX_BODY_BYTES) -> dict:
        if len(self.body) > limit:
            raise ServiceError(413, "too_large", "Body too large")
        try:
            value = json.loads(self.body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            value = None
        if not isinstance(value, dict):
            raise ServiceError(400, "bad_json", "Body must be a JSON object")
        return value


@dataclass
class Response:
    status: int
    body: bytes
    headers: Dict[str, str]


@dataclass
class _Session:
    caller_id: str
    expires: int


def _int_of(value: object) -> Optional[int]:
    """A whole number (7 or 7.0) as an int, otherwise None. (A JSON true/false is no number.)"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


class BookingApp:
    def __init__(self, config: Config, clock: Optional[SystemClock] = None, log: Optional[Callable[[str], None]] = None,
                 storage: Optional[Storage] = None) -> None:
        self.config = config
        self.clock = clock or SystemClock()
        self.log = log or (lambda message: None)

        with open(config.seed_file, "r", encoding="utf-8") as handle:
            seed = json.load(handle)
        self.campus = CampusSystemService(seed["users"])
        self.storage: Storage = storage or create_storage(config)
        self.storage.ensure_seed(seed, self.campus.all_records())

        self.opening_hours = OpeningHoursService(config.open_time, config.close_time, config.max_reservation_minutes)
        self.ghost_room_service = ReportGhostRoomService(self.storage)
        self.boards = SensorBoards(self.storage, self.clock, config, self.ghost_room_service)
        self.reservations = RequestReservationService(
            self.storage, self.opening_hours, self.clock, config,
            on_change=lambda reservation: self.loop.sync_boards(self.clock.now()))
        self.loop = GhostRoomLoop(self.storage, self.boards, self.reservations, config, self.log)
        self.log_in = LogInService(self.campus, self.storage, self.clock, config)
        self.lost_items = ReportLostItemService(self.storage, self.clock)
        self.floor_map = FloorMapService(self.storage, config, seed.get("map"), seed.get("lostAndFoundRoom"))
        self.sessions: Dict[str, _Session] = {}

        self._routes: List[Tuple[str, Pattern[str], Callable[..., Tuple[int, dict]]]] = []
        self._register_routes()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ---- views ----

    def _caller_name(self, caller_id: Optional[str]) -> Optional[str]:
        caller = self.storage.get_caller(caller_id) if caller_id else None
        return caller.name if caller else None

    @staticmethod
    def _public_caller(c: Caller) -> dict:
        return {"id": c.id, "name": c.name, "email": c.email, "role": c.role, "matrikelnummer": c.matrikelnummer}

    def _reservation_view(self, r: Reservation, now: int) -> dict:
        config = self.config
        resource = self.storage.get_resource(r.resource_id)
        monitoring = None
        if self.boards.has_sensor(r.resource_id) and r.status == ACTIVE:
            online = any(self.boards.describe(b)["online"] for b in self.boards.boards_of_room(r.resource_id))
            # Presence over the window being judged: after a ghost mark, the time since the mark.
            if r.ghost_reservation:
                since = max(now - config.ghost_cancel_minutes * 60000, r.when_marked_as_ghost_reservation)
            else:
                since = max(now - config.ghost_window_minutes * 60000, r.date_n_time_start, r.monitor_from or 0)
            samples, average = self.storage.detection_average(resource.id, since, now) if r.is_in_progress(now) and resource else (0, None)
            monitoring = {"sensor": True, "online": online, "occupancy": average, "samples": samples}
        marked = r.when_marked_as_ghost_reservation
        return {
            "id": r.id,
            "resourceId": r.resource_id,
            "resourceName": resource.name if resource else r.resource_id,
            "roomCapacity": resource.number_of_seats if isinstance(resource, Room) else None,
            "date": local_date(r.date_n_time_start),
            "from": local_hm(r.date_n_time_start),
            "till": local_end_hm(r.date_n_time_start, r.date_n_time_end),
            "seats": r.seats,
            "status": r.status,
            "ghostReservation": r.ghost_reservation,
            "whenMarkedAsGhostReservation": iso(marked) if marked else None,
            "ghostCancelAt": iso(marked + config.ghost_cancel_minutes * 60000) if r.ghost_reservation and r.status == ACTIVE else None,
            "inProgress": r.is_in_progress(now),
            "monitoring": monitoring,
        }

    def _item_view(self, i: LostItem) -> dict:
        return {
            "id": i.id, "name": i.name, "status": i.status, "roomId": i.where_was_found, "dateOfFound": i.date_of_found,
            "timeOfFound": i.time_of_found, "description": i.description, "founder": self._caller_name(i.founder_id),
            "receiver": self._caller_name(i.receiver_id), "receiverId": i.receiver_id,
            "dateOfReturn": iso(i.date_of_return) if i.date_of_return else None, "correspondingRequestId": i.corresponding_request_id,
        }

    def _request_view(self, q: LostItemRequest) -> dict:
        return {
            "id": q.id, "name": q.name, "roomId": q.where_was_lost, "dateOfLoss": q.date_of_loss, "timeOfLoss": q.time_of_loss,
            "description": q.description, "requester": self._caller_name(q.requester_id), "requesterId": q.requester_id,
            "lostItemId": q.lost_item_id,
            # cancelled by the requester, found (the item was given back to them) or still open
            "status": REQUEST_CANCELLED if q.status == REQUEST_CANCELLED else ("found" if q.is_found else "open"),
            "createdAt": iso(q.created_at),
        }

    # ---- request checks ----

    @staticmethod
    def _trusted_browser_request(req: Request) -> bool:
        """Browsers may send cross-site POSTs without asking only for "simple" content types, so
        changes must be JSON sent by this server's own pages."""
        if not req.header("content-type").lower().startswith("application/json"):
            return False
        origin = req.header("origin")
        return not origin or origin == f"http://{req.header('host')}"

    def _require_json_from_this_page(self, req: Request) -> None:
        if not self._trusted_browser_request(req):
            raise ServiceError(403, "untrusted", "Requests must be JSON sent by the application")

    @staticmethod
    def _require_local_machine(req: Request) -> None:
        if req.client_ip not in LOOPBACK:
            raise ServiceError(403, "local_only", "Only available on the computer running the backend")

    def _authenticate(self, req: Request) -> Optional[Caller]:
        match = re.fullmatch(r"Bearer ([A-Za-z0-9_-]{20,})", req.header("authorization"))
        if not match:
            return None
        token = match.group(1)
        session = self.sessions.get(token)
        now = self.clock.now()
        if session is None or session.expires < now:
            self.sessions.pop(token, None)
            return None
        session.expires = now + int(self.config.session_hours * 3600000)
        return self.storage.get_caller(session.caller_id)

    def _require_caller(self, req: Request) -> Caller:
        caller = self._authenticate(req)
        if caller is None:
            raise ServiceError(401, "login_required", "Please log in.")
        return caller

    def _device_authorized(self, req: Request) -> bool:
        if not self.config.device_token:
            return True
        return hmac.compare_digest(req.header("x-device-token").encode("utf-8"), self.config.device_token.encode("utf-8"))

    @staticmethod
    def _device_id(req: Request) -> str:
        device = req.header("x-device-id", "default")
        return device if re.fullmatch(r"[A-Za-z0-9_-]{1,32}", device) else "default"

    def _start_session(self, caller: Caller) -> dict:
        token = secrets.token_urlsafe(24)
        self.sessions[token] = _Session(caller.id, self.clock.now() + int(self.config.session_hours * 3600000))
        return {"token": token, "caller": self._public_caller(caller)}

    # ---- routes ----

    def _route(self, method: str, pattern: str) -> Callable:
        compiled = re.compile(pattern + r"\Z")

        def register(handler: Callable[..., Tuple[int, dict]]) -> Callable[..., Tuple[int, dict]]:
            self._routes.append((method, compiled, handler))
            return handler

        return register

    def _register_routes(self) -> None:
        route = self._route

        @route("POST", r"/api/login")
        def login(req: Request) -> Tuple[int, dict]:
            self._require_json_from_this_page(req)
            body = req.json()
            return 200, self._start_session(self.log_in.log_in_via_name_or_matrikelnummer_n_pass(body.get("name"), body.get("password")))

        @route("POST", r"/api/login/nfc")
        def login_nfc(req: Request) -> Tuple[int, dict]:
            self._require_json_from_this_page(req)
            body = req.json()
            return 200, self._start_session(self.log_in.log_in_via_nfc(body.get("tag")))

        @route("POST", r"/api/logout")
        def logout(req: Request) -> Tuple[int, dict]:
            match = re.fullmatch(r"Bearer (\S+)", req.header("authorization"))
            if match:
                self.sessions.pop(match.group(1), None)
            return 200, {"ok": True}

        @route("GET", r"/api/me")
        def me(req: Request) -> Tuple[int, dict]:
            return 200, {"caller": self._public_caller(self._require_caller(req))}

        @route("GET", r"/api/resources")
        def resources(req: Request) -> Tuple[int, dict]:
            self._require_caller(req)
            config = self.config
            now = self.clock.now()
            date = (req.query.get("date") or [""])[0] or local_date(now)
            day_start = parse_local(date, "00:00")
            if day_start is None:
                raise ServiceError(400, "date", "Invalid date")
            day_end = day_start + 24 * 3600000
            listing = []
            for r in self.storage.list_resources():
                busy = [
                    {"from": local_hm(max(x.date_n_time_start, day_start)), "till": "24:00" if x.date_n_time_end >= day_end else local_hm(x.date_n_time_end)}
                    for x in self.storage.active_reservations(r.id, day_start, day_end)
                ]
                busy.sort(key=lambda interval: interval["from"])
                listing.append({
                    "id": r.id,
                    "name": r.name,
                    "type": r.kind,
                    "capacity": r.number_of_seats if isinstance(r, Room) else None,
                    "hasSensor": self.boards.has_sensor(r.id),
                    "staffMembers": [name for name in (self._caller_name(s) for s in r.staff_members) if name],
                    "busy": busy,
                })
            return 200, {
                "date": date,
                "now": iso(now),
                "opening": config.open_time,
                "closing": config.close_time,
                "maxMinutes": config.max_reservation_minutes,
                "ghostWindowMinutes": config.ghost_window_minutes,
                "ghostCancelMinutes": config.ghost_cancel_minutes,
                "ghostThreshold": config.occupancy_threshold,
                "cancelThreshold": config.cancel_threshold,
                "resources": listing,
            }

        # The floor plan alone (no reservations, no login): the page that is shown after the automatic
        # logout at the end of a lost or found report needs it to show where the Lost and Found room is.
        @route("GET", r"/api/floor-plan")
        def floor_plan(req: Request) -> Tuple[int, dict]:
            return 200, self.floor_map.floor_plan()

        # The University Map: every room, where it is drawn and whether it is free, reserved or a ghost.
        @route("GET", r"/api/map")
        def university_map(req: Request) -> Tuple[int, dict]:
            self._require_caller(req)
            return 200, self.floor_map.describe(self.clock.now())

        @route("POST", r"/api/reservations")
        def reserve(req: Request) -> Tuple[int, dict]:
            self._require_json_from_this_page(req)
            caller = self._require_caller(req)
            body = req.json()
            raw = body.get("seats")
            seats: Optional[int] = None
            if raw is not None and raw != "":
                try:
                    number = float(raw)
                except (TypeError, ValueError, OverflowError):
                    number = float("nan")
                if not number.is_integer():
                    raise ServiceError(400, "seats", "Enter a valid number of seats.")
                seats = int(number)
            reservation = self.reservations.request_reservation(
                caller, str(body.get("resourceId") or ""), parse_local(body.get("date"), body.get("from")),
                parse_local(body.get("date"), body.get("till")), seats)
            return 201, {"reservation": self._reservation_view(reservation, self.clock.now())}

        @route("GET", r"/api/me/reservations")
        def my_reservations(req: Request) -> Tuple[int, dict]:
            caller = self._require_caller(req)
            now = self.clock.now()
            recent = now - 24 * 3600000
            mine = [r for r in self.storage.reservations_of_caller(caller.id)
                    if not r.dismissed and (r.status == ACTIVE or (r.cancelled_at or r.date_n_time_end) >= recent)]
            mine.sort(key=lambda r: r.date_n_time_start)
            return 200, {"reservations": [self._reservation_view(r, now) for r in mine]}

        @route("DELETE", r"/api/reservations/" + _ID)
        def cancel(req: Request, reservation_id: str) -> Tuple[int, dict]:
            caller = self._require_caller(req)
            reservation = self.storage.get_reservation(reservation_id)
            if reservation is None:
                raise ServiceError(404, "unknown_reservation", "This reservation does not exist.")
            reservation = self.reservations.cancel_reservation(caller, reservation.resource_id, reservation_id)
            return 200, {"reservation": self._reservation_view(reservation, self.clock.now())}

        # Delete a cancelled reservation (cancelled by the owner or as a ghost) from my list.
        @route("DELETE", r"/api/me/reservations/" + _ID)
        def dismiss(req: Request, reservation_id: str) -> Tuple[int, dict]:
            self.reservations.dismiss_reservation(self._require_caller(req), reservation_id)
            return 200, {"ok": True}

        @route("POST", r"/api/lost-items")
        def report_lost_item(req: Request) -> Tuple[int, dict]:
            self._require_json_from_this_page(req)
            caller = self._require_caller(req)
            body = req.json()
            item = self.lost_items.report_lost_item(caller, str(body.get("roomId") or ""), body.get("dateOfFound"),
                                                    body.get("description"), body.get("timeOfFound"))
            return 201, {"item": self._item_view(item)}

        @route("POST", r"/api/lost-item-requests")
        def request_lost_item(req: Request) -> Tuple[int, dict]:
            self._require_json_from_this_page(req)
            caller = self._require_caller(req)
            body = req.json()
            request = self.lost_items.request_lost_item(caller, str(body.get("roomId") or ""), body.get("dateOfLoss"),
                                                        body.get("description"), body.get("timeOfLoss"))
            return 201, {"request": self._request_view(request)}

        @route("POST", r"/api/lost-items/" + _ID + r"/return")
        def return_lost_item(req: Request, item_id: str) -> Tuple[int, dict]:
            self._require_json_from_this_page(req)
            caller = self._require_caller(req)
            body = req.json()
            item = self.lost_items.lost_item_return(caller, item_id, body.get("requestId") or None, body.get("receiverId") or None)
            return 200, {"item": self._item_view(item)}

        @route("GET", r"/api/lost-items")
        def list_lost_items(req: Request) -> Tuple[int, dict]:
            caller = self._require_caller(req)
            items = [i for i in self.storage.list_lost_items() if caller.is_staff or i.founder_id == caller.id]
            return 200, {"items": [self._item_view(i) for i in items]}

        @route("GET", r"/api/lost-item-requests")
        def list_lost_item_requests(req: Request) -> Tuple[int, dict]:
            caller = self._require_caller(req)
            requests = [q for q in self.storage.list_lost_item_requests() if caller.is_staff or (q.requester_id == caller.id and not q.dismissed)]
            return 200, {"requests": [self._request_view(q) for q in requests]}

        @route("GET", r"/api/me/lost-item-requests")
        def my_lost_item_requests(req: Request) -> Tuple[int, dict]:
            caller = self._require_caller(req)
            mine = [q for q in self.storage.lost_item_requests_of_caller(caller.id) if not q.dismissed]
            mine.sort(key=lambda q: q.created_at, reverse=True)  # the newest first
            return 200, {"requests": [self._request_view(q) for q in mine]}

        @route("DELETE", r"/api/lost-item-requests/" + _ID)
        def cancel_lost_item_request(req: Request, request_id: str) -> Tuple[int, dict]:
            request = self.lost_items.cancel_lost_item_request(self._require_caller(req), request_id)
            return 200, {"request": self._request_view(request)}

        # Delete a cancelled request from my list.
        @route("DELETE", r"/api/me/lost-item-requests/" + _ID)
        def dismiss_lost_item_request(req: Request, request_id: str) -> Tuple[int, dict]:
            self.lost_items.dismiss_lost_item_request(self._require_caller(req), request_id)
            return 200, {"ok": True}

        # The board: asks what to do, then reports one measurement per second while running.
        @route("GET", r"/api/command")
        def command(req: Request) -> Tuple[int, dict]:
            if not self._device_authorized(req):
                raise ServiceError(401, "device_token", "Bad device token")
            return 200, self.boards.command_for(self._device_id(req))

        @route("POST", r"/api/measurement")
        def measurement(req: Request) -> Tuple[int, dict]:
            if not self._device_authorized(req):
                raise ServiceError(401, "device_token", "Bad device token")
            m = req.json(MAX_MEASUREMENT_BYTES)
            epoch, step, t_ms, present = _int_of(m.get("epoch")), _int_of(m.get("step")), _int_of(m.get("t_ms")), m.get("present")
            if epoch is None or step is None or step < 0 or t_ms is None or t_ms < 0 or not isinstance(present, bool):
                raise ServiceError(400, "bad_measurement", 'Expected {"epoch","step","t_ms","present"}')
            return 200, self.boards.record_measurement(self._device_id(req), {"epoch": epoch, "step": step, "t_ms": t_ms, "present": present})

        # Developer tools for the sensor page (this computer only).
        @route("GET", r"/api/sensors")
        def sensors(req: Request) -> Tuple[int, dict]:
            self._require_local_machine(req)
            return 200, {
                "boards": [self.boards.describe(b) for b in self.storage.list_boards()],
                "rooms": [r.id for r in self.storage.list_resources() if isinstance(r, Room)],
                "now": iso(self.clock.now()),
            }

        @route("PUT", r"/api/sensors/" + _ID)
        def update_sensor(req: Request, board_id: str) -> Tuple[int, dict]:
            self._require_local_machine(req)
            self._require_json_from_this_page(req)
            body = req.json()
            board = self.storage.get_board(board_id)
            if "roomId" in body:
                room_id = body["roomId"]
                if room_id is not None and (not isinstance(room_id, str) or self.storage.get_resource(room_id) is None):
                    raise ServiceError(400, "unknown_room", "This room does not exist.")
            if "override" in body and body["override"] not in ("auto", "on", "off"):
                raise ServiceError(400, "override", "override is auto, on or off")
            if "roomId" in body:
                board.room_id = body["roomId"]
            if "override" in body:
                self.boards.set_override(board, body["override"])
            self.storage.save_board(board)
            self.loop.sync_boards(self.clock.now())
            return 200, {"board": self.boards.describe(self.storage.get_board(board_id))}

        @route("GET", r"/api/sensors/" + _ID + r"/detections")
        def sensor_detections(req: Request, board_id: str) -> Tuple[int, dict]:
            self._require_local_machine(req)
            board = self.storage.get_board(board_id)
            try:
                limit = int((req.query.get("limit") or ["120"])[0]) or 120
            except ValueError:
                limit = 120
            limit = min(max(limit, 1), 1000)
            room = self.storage.get_resource(board.room_id) if board.room_id else None
            detections = self.storage.latest_detections(room.id, limit) if room else []
            return 200, {"roomId": board.room_id, "detections": [{"value": d.value, "at": iso(d.date_n_time_detection)} for d in detections]}

    # ---- request handling ----

    @staticmethod
    def _json_response(status: int, value: object) -> Response:
        body = json.dumps(value, separators=(",", ":")).encode("utf-8")
        return Response(status, body, {
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        })

    @staticmethod
    def _page_response(name: str) -> Response:
        with open(os.path.join(PUBLIC_DIR, name), "rb") as handle:
            body = handle.read()
        return Response(200, body, {
            "Content-Type": "text/html; charset=utf-8",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": CSP,
        })

    @staticmethod
    def _font_response(name: str) -> Response:
        # The name matched FONT_PATH, so it holds no path separators.
        path = os.path.join(PUBLIC_DIR, "fonts", name)
        if not os.path.isfile(path):
            raise ServiceError(404, "not_found", "Not found")
        with open(path, "rb") as handle:
            body = handle.read()
        return Response(200, body, {
            "Content-Type": "font/woff2",
            "Cache-Control": "public, max-age=86400",
            "X-Content-Type-Options": "nosniff",
        })

    def handle(self, req: Request) -> Response:
        try:
            if req.method == "GET" and req.path in PAGES:
                return self._page_response(PAGES[req.path])
            font = FONT_PATH.match(req.path) if req.method == "GET" else None
            if font is not None:
                return self._font_response(font.group(1))
            for method, pattern, handler in self._routes:
                match = pattern.match(req.path) if method == req.method else None
                if match is None:
                    continue
                with self.storage.transaction():
                    status, body = handler(req, *match.groups())
                return self._json_response(status, body)
            raise ServiceError(404, "not_found", "Not found")
        except ServiceError as error:
            return self._json_response(error.status, {"error": error.message, "code": error.code})
        except Exception:  # a bug: say nothing about it to the caller
            traceback.print_exc(file=sys.stderr)
            return self._json_response(500, {"error": "Internal error", "code": "internal"})

    @staticmethod
    def parse_query(raw_query: str) -> Dict[str, List[str]]:
        return parse_qs(raw_query, keep_blank_values=True)

    # ---- the loop ----

    def tick(self) -> None:
        now = self.clock.now()
        with self.storage.transaction():
            for token in [t for t, s in self.sessions.items() if s.expires < now]:
                del self.sessions[token]
            self.loop.tick(now)

    def start(self) -> None:
        self.tick()
        interval = max(0.2, self.config.loop_seconds)

        def run() -> None:
            while not self._stop.wait(interval):
                try:
                    self.tick()
                except Exception:
                    traceback.print_exc(file=sys.stderr)

        self._thread = threading.Thread(target=run, name="ghost-room-loop", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self.storage.close()
