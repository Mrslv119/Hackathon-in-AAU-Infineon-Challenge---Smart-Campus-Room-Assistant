"""Room booking backend with ghost-reservation detection.

No third-party packages: run with `python server.py` (Python 3.9 or newer). See ../README.md.
"""
import sys

if sys.version_info < (3, 9):
    sys.exit("This backend needs Python 3.9 or newer; this is Python %d.%d. Start it with a newer Python (for example python3.12 server.py)." % sys.version_info[:2])

import signal
import time

from booking.app import BookingApp
from booking.config import load_config
from booking.http_server import create_server


def log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def main() -> int:
    config = load_config()
    app = BookingApp(config, log=log)
    try:
        server = create_server(app, config.host, config.port)
    except OSError as error:
        print(f"Cannot listen on {config.host}:{config.port} ({error}). Another program may use the port: "
              "set PORT to another number.", file=sys.stderr)
        app.close()
        return 1

    shown = "localhost" if config.host in ("0.0.0.0", "::") else config.host
    print(f"Booking system:  http://{shown}:{config.port}/")
    print(f"Sensor monitor:  http://{shown}:{config.port}/sensor")
    print(f"The board should use host.velxio.internal (Velxio local gateway) or this computer's LAN address, port {config.port}.")
    print(f"Ghost rule: more than {config.ghost_window_minutes:g} min after the start, an average presence below "
          f"{config.occupancy_threshold * 100:g}% over the last {config.ghost_window_minutes:g} min marks a ghost reservation; "
          f"if the average over the next {config.ghost_cancel_minutes:g} min is below {config.cancel_threshold * 100:g}%, it is cancelled.")
    if config.host not in ("127.0.0.1", "localhost"):
        print("Listening beyond this computer: anyone on that network can reach the booking system.")
    if config.device_token:
        print("Device endpoints require the X-Device-Token header.")
    sys.stdout.flush()

    signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(0))
    app.start()
    try:
        server.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        server.server_close()
        app.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
