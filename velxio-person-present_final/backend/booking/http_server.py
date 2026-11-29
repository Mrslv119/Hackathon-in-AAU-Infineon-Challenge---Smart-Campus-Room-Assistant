"""Connects BookingApp to a real HTTP server (standard library only)."""
from __future__ import annotations

import socket
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Type
from urllib.parse import urlsplit

from .app import BookingApp, Request

MAX_BODY_BYTES = 16 * 1024  # nothing the application sends is larger; more is refused without reading it


class BookingServer(ThreadingHTTPServer):
    daemon_threads = True  # a stuck client must not keep the program from ending
    request_queue_size = 32

    def __init__(self, address, handler_class, app: BookingApp) -> None:
        self.app = app
        if ":" in address[0]:
            self.address_family = socket.AF_INET6
        super().__init__(address, handler_class)

    def handle_error(self, request, client_address) -> None:
        # A board or browser that hangs up in the middle of a request is not worth a stack trace.
        error = sys.exc_info()[1]
        if not isinstance(error, (ConnectionError, TimeoutError)):
            super().handle_error(request, client_address)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # keeps connections open; every answer has a Content-Length
    timeout = 30  # seconds an idle or stalled connection may take

    server: BookingServer

    def _serve(self) -> None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        json_type = {"Content-Type": "application/json; charset=utf-8"}
        if length < 0 or length > MAX_BODY_BYTES:
            self.close_connection = True  # the body is not read, so the connection cannot be reused
            if length < 0:
                self._send(400, b'{"error":"Bad Content-Length","code":"bad_request"}', json_type)
            else:
                self._send(413, b'{"error":"Body too large","code":"too_large"}', json_type)
            return
        body = self.rfile.read(length) if length else b""
        parts = urlsplit(self.path)
        request = Request(
            method=self.command,
            path=parts.path,
            query=BookingApp.parse_query(parts.query),
            headers={name.lower(): value for name, value in self.headers.items()},
            body=body,
            client_ip=self.client_address[0],
        )
        response = self.server.app.handle(request)
        self._send(response.status, response.body, response.headers)

    def _send(self, status: int, body: bytes, headers: dict) -> None:
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _serve

    def log_message(self, format: str, *args) -> None:  # no line per request
        pass


def create_server(app: BookingApp, host: str, port: int) -> BookingServer:
    handler: Type[_Handler] = _Handler
    return BookingServer((host, port), handler, app)
