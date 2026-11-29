"""The ghost reservation rules and the sensor board protocol, with a fake clock.

Like test_api.py, every test runs with the JSON storage and with DetachedJsonStorage (copies, like a database)."""
import unittest

from booking.model import Detection
from booking.storage.json_file import JsonFileStorage

from .helpers import DetachedJsonStorage, at, start_app

MIN = 60000


class GhostTestsMixin:
    storage_class = JsonFileStorage

    def start(self, env=None, **kwargs):
        running = start_app(env, storage_class=self.storage_class, **kwargs)
        self.addCleanup(running.stop)
        return running

    def setup_reservation(self, env=None, from_="10:00", till="12:00"):
        """Reserves A-101 (the room with the board) on behalf of alice and returns helpers to drive time.
        The booking is made at 09:00, so a reservation from 10:00 is still in the future."""
        s = self.start(env, clock=_clock_at_nine())
        alice = s.login("alice")
        made = s.call("POST", "/api/reservations", {"resourceId": "A-101", "date": "2030-06-10", "from": from_, "till": till}, alice)
        self.assertEqual(made.status, 201, made.data)
        rid = made.data["reservation"]["id"]
        return _Scenario(self, s, alice, rid)

    def test_the_board_is_on_only_while_the_reservation_is_in_progress(self):
        c = self.setup_reservation()
        c.goto(at(9, 59))
        self.assertEqual(c.command(), {"run": False, "epoch": 0})  # turn_on_board happens at the start
        c.goto(at(10, 0))
        self.assertEqual(c.command(), {"run": True, "epoch": 1})
        c.goto(at(11, 59))
        self.assertEqual(c.command(), {"run": True, "epoch": 1})
        c.goto(at(12, 0))
        self.assertEqual(c.command(), {"run": False, "epoch": 1})  # turn_off_the_board at the end
        self.assertEqual(c.res().status, "completed")
        self.assertFalse(c.res().ghost_reservation)
        self.assertEqual(c.s.app.storage.active_reservations("A-101"), [])

    def test_nobody_detected_ghost_after_more_than_15_minutes_cancelled_after_5_more_minutes(self):
        c = self.setup_reservation()
        s = c.s

        # Nobody is detected from the start.
        c.feed(at(10, 0), at(10, 15), False)  # exactly 15 minutes: not "more than"
        self.assertFalse(c.res().ghost_reservation)
        c.feed(at(10, 15) + 10000, at(10, 16), False)
        self.assertTrue(c.res().ghost_reservation)
        self.assertEqual(c.res().status, "active")
        marked = c.res().when_marked_as_ghost_reservation
        self.assertTrue(at(10, 15) < marked <= at(10, 16))
        view = s.call("GET", "/api/me/reservations", token=c.alice).data["reservations"][0]
        self.assertTrue(view["ghostReservation"])
        self.assertEqual(view["ghostCancelAt"], _iso(marked + 5 * MIN))
        settings = s.call("GET", "/api/resources?date=2030-06-10", token=c.alice).data
        self.assertEqual([settings["ghostThreshold"], settings["cancelThreshold"]], [0.4, 0.1])

        # The reservation is monitored for 5 more minutes, still blocking the room.
        c.feed(marked + 10000, marked + 5 * MIN, False)
        self.assertEqual(c.res().status, "active")
        bob = s.login("bob")
        blocked = s.call("POST", "/api/reservations", {"resourceId": "A-101", "date": "2030-06-10", "from": "10:30", "till": "11:00"}, bob)
        self.assertEqual(blocked.data["code"], "reserved")

        # Nobody came: it is cancelled, the room is free and the board turns off.
        c.feed(marked + 5 * MIN + 10000, marked + 5 * MIN + 10000, False)
        self.assertEqual(c.res().status, "cancelled_ghost")
        self.assertEqual(s.app.storage.active_reservations("A-101"), [])
        self.assertFalse(c.command()["run"])
        free = s.call("POST", "/api/reservations", {"resourceId": "A-101", "date": "2030-06-10", "from": "10:30", "till": "11:00"}, bob)
        self.assertEqual(free.status, 201)
        mine = s.call("GET", "/api/me/reservations", token=c.alice)
        self.assertEqual([[r["status"], r["ghostReservation"]] for r in mine.data["reservations"]], [["cancelled_ghost", True]])

        # The owner deletes the ghost-cancelled reservation from the list; it was removed once, not twice.
        self.assertEqual(s.call("DELETE", f"/api/me/reservations/{c.rid}", token=c.alice).status, 200)
        self.assertEqual(len(s.call("GET", "/api/me/reservations", token=c.alice).data["reservations"]), 0)
        self.assertEqual(c.res().status, "cancelled_ghost")

    def test_somebody_in_the_room_never_a_ghost(self):
        c = self.setup_reservation()
        c.feed(at(10, 0), at(10, 40), True)
        self.assertFalse(c.res().ghost_reservation)
        # 50 % present over the window is enough (the limit is 40 %).
        n = [0]

        def half(t):
            n[0] += 1
            return n[0] % 2 == 1

        c.feed(at(10, 40) + 10000, at(10, 56), half)
        self.assertFalse(c.res().ghost_reservation)

    def test_a_ghost_needs_an_average_presence_below_40_percent(self):
        c = self.setup_reservation()
        storage = c.s.app.storage
        c.goto(at(10, 0))  # the board is on
        # 10 detections, 4 of them "present": exactly 40 %
        for i in range(10):
            storage.add_detection("A-101", Detection(1 if i < 4 else 0, at(10, 1 + i)))
        c.goto(at(10, 15, 10) + 30000)
        self.assertFalse(c.res().ghost_reservation)
        storage.add_detection("A-101", Detection(0, at(10, 15) + 20000))  # 4 of 11: about 36 %
        c.goto(at(10, 15) + 40000)
        self.assertTrue(c.res().ghost_reservation)

    def test_only_the_last_15_minutes_count(self):
        c = self.setup_reservation()
        c.feed(at(10, 0), at(10, 10), True)  # people at first ...
        self.assertFalse(c.res().ghost_reservation)
        c.feed(at(10, 10) + 10000, at(10, 24, 10), False)  # ... then they leave
        self.assertTrue(c.res().ghost_reservation)
        self.assertTrue(at(10, 15) < c.res().when_marked_as_ghost_reservation <= at(10, 24))

    def test_some_presence_marked_as_ghost_but_not_cancelled_and_the_mark_is_lifted(self):
        c = self.setup_reservation()
        c.feed(at(10, 0), at(10, 16), False)
        self.assertTrue(c.res().ghost_reservation)
        marked = c.res().when_marked_as_ghost_reservation

        # Somebody is there 20 % of the time: not below 10 %, so it is not cancelled.
        n = [0]

        def some(t):
            n[0] += 1
            return (n[0] - 1) % 5 == 0

        c.feed(marked + 10000, marked + 5 * MIN + 10000, some)
        self.assertEqual(c.res().status, "active")
        self.assertFalse(c.res().ghost_reservation)
        self.assertIsNone(c.res().when_marked_as_ghost_reservation)
        lifted = c.res().monitor_from
        self.assertTrue(marked + 5 * MIN < lifted <= marked + 5 * MIN + 10000)

        # Monitoring starts over: no new mark before another full 15 minutes have passed ...
        c.feed(lifted + 10000, lifted + 15 * MIN, some)
        self.assertFalse(c.res().ghost_reservation)
        # ... then 20 % is still below 40 %.
        c.feed(lifted + 15 * MIN + 10000, lifted + 15 * MIN + 30000, some)
        self.assertTrue(c.res().ghost_reservation)
        self.assertGreater(c.res().when_marked_as_ghost_reservation, lifted + 15 * MIN)

    def test_a_silent_sensor_after_the_ghost_mark_does_not_cancel(self):
        c = self.setup_reservation()
        c.feed(at(10, 0), at(10, 16), False)
        self.assertTrue(c.res().ghost_reservation)
        marked = c.res().when_marked_as_ghost_reservation
        c.goto(marked + 20 * MIN)  # no measurements at all
        self.assertEqual(c.res().status, "active")
        self.assertTrue(c.res().ghost_reservation)
        c.feed(marked + 20 * MIN + 10000, marked + 20 * MIN + 40000, False)
        self.assertEqual(c.res().status, "cancelled_ghost")

    def test_a_silent_sensor_proves_nothing_no_samples_no_ghost(self):
        c = self.setup_reservation()
        c.goto(at(10, 0))
        self.assertTrue(c.command()["run"])
        c.goto(at(10, 30))
        c.goto(at(11, 0))
        self.assertFalse(c.res().ghost_reservation)
        self.assertEqual(c.res().status, "active")

    def test_a_short_reservation_ends_before_it_can_be_marked(self):
        c = self.setup_reservation(till="10:10")
        c.feed(at(10, 0), at(10, 9), False)
        c.goto(at(10, 10))
        self.assertEqual(c.res().status, "completed")
        self.assertFalse(c.res().ghost_reservation)

    def test_a_ghost_mark_that_has_not_expired_is_overtaken_by_the_end_of_the_reservation(self):
        c = self.setup_reservation(till="10:20")
        c.feed(at(10, 0), at(10, 16), False)
        self.assertTrue(c.res().ghost_reservation)
        c.goto(at(10, 20))
        self.assertEqual(c.res().status, "completed")  # over before the 5 minutes passed
        self.assertTrue(c.res().ghost_reservation)

    def test_rooms_without_a_board_are_never_marked(self):
        s = self.start()
        alice = s.login("alice")
        made = s.call("POST", "/api/reservations", {"resourceId": "B-204", "date": "2030-06-10", "from": "10:00", "till": "11:00"}, alice)
        self.assertIsNone(made.data["reservation"]["monitoring"])
        rid = made.data["reservation"]["id"]
        s.clock.t = at(10, 40)
        s.app.tick()
        self.assertFalse(s.app.storage.get_reservation(rid).ghost_reservation)
        s.clock.t = at(11, 0)
        s.app.tick()
        self.assertEqual(s.app.storage.get_reservation(rid).status, "completed")

    def test_back_to_back_reservations_in_one_room_the_board_keeps_running_a_new_run_only_after_a_gap(self):
        c = self.setup_reservation(till="11:00")
        for from_, till in (("11:00", "12:00"), ("13:00", "14:00")):
            c.s.call("POST", "/api/reservations", {"resourceId": "A-101", "date": "2030-06-10", "from": from_, "till": till}, c.alice)
        c.goto(at(10, 30))
        self.assertEqual(c.command(), {"run": True, "epoch": 1})
        c.goto(at(11, 30))
        self.assertEqual(c.command(), {"run": True, "epoch": 1})
        c.goto(at(12, 30))
        self.assertEqual(c.command(), {"run": False, "epoch": 1})
        c.goto(at(13, 5))
        self.assertEqual(c.command(), {"run": True, "epoch": 2})

    def test_measurement_protocol_stale_runs_and_unknown_rooms_are_ignored(self):
        c = self.setup_reservation()
        s = c.s

        def send(body, headers=None):
            return s.call("POST", "/api/measurement", body, headers=headers)

        c.goto(at(9, 0))
        r = send({"epoch": 0, "step": 0, "t_ms": 0, "present": True})
        self.assertIs(r.data["accepted"], False)  # not running yet
        c.goto(at(10, 0))
        epoch = c.command()["epoch"]
        r = send({"epoch": epoch, "step": 0, "t_ms": 40, "present": True})
        self.assertEqual([r.status, r.data["accepted"], r.data["run"]], [200, True, True])
        r = send({"epoch": epoch + 1, "step": 1, "t_ms": 1040, "present": True})
        self.assertIs(r.data["accepted"], False)
        self.assertEqual(send({"epoch": epoch, "step": 1, "t_ms": 1040, "present": "yes"}).status, 400)
        self.assertEqual(send({"epoch": epoch, "step": -1, "t_ms": 1040, "present": True}).status, 400)
        self.assertEqual(send({"epoch": True, "step": 1, "t_ms": 1040, "present": True}).status, 400)
        self.assertEqual(send({"epoch": epoch, "step": 1.0, "t_ms": 1040.0, "present": True}).status, 200)  # whole numbers are fine
        self.assertEqual(send("x" * 3000).status, 413)

        # A board without a room is told to stay off.
        r = s.call("GET", "/api/command", headers={"X-Device-Id": "spare-1"})
        self.assertEqual(r.data, {"run": False, "epoch": 0})
        r = send({"epoch": 0, "step": 0, "t_ms": 0, "present": True}, {"X-Device-Id": "spare-1"})
        self.assertIs(r.data["accepted"], False)
        # ... until it is put into a room.
        s.call("PUT", "/api/sensors/spare-1", {"roomId": "B-204"})
        self.assertEqual(s.app.storage.get_board("spare-1").room_id, "B-204")
        # (nothing is reserved in B-204, so it still stays off)
        r = s.call("GET", "/api/command", headers={"X-Device-Id": "spare-1"})
        self.assertIs(r.data["run"], False)

    def test_manual_override_for_testing_and_the_device_token(self):
        c = self.setup_reservation({"DEVICE_TOKEN": "secret-token"})
        s = c.s
        self.assertEqual(s.call("GET", "/api/command").status, 401)
        self.assertEqual(s.call("GET", "/api/command", headers={"X-Device-Token": "secret-token"}).status, 200)
        self.assertEqual(s.call("POST", "/api/measurement", {"epoch": 0, "step": 0, "t_ms": 0, "present": True}).status, 401)

        def authed():
            return s.call("GET", "/api/command", headers={"X-Device-Token": "secret-token"}).data

        c.goto(at(9, 0))
        self.assertIs(authed()["run"], False)
        s.call("PUT", "/api/sensors/default", {"override": "on"})  # run although nothing is reserved now
        self.assertEqual(authed(), {"run": True, "epoch": 1})
        c.goto(at(9, 5))
        self.assertIs(authed()["run"], True)  # the loop does not switch it off
        s.call("PUT", "/api/sensors/default", {"override": "auto"})
        c.goto(at(9, 6))
        self.assertIs(authed()["run"], False)

    def test_shortened_ghost_rules_from_the_environment(self):
        c = self.setup_reservation({"GHOST_WINDOW_MINUTES": "1", "GHOST_CANCEL_MINUTES": "2", "MIN_DETECTIONS": "3"})
        c.feed(at(10, 0), at(10, 1), False)
        self.assertFalse(c.res().ghost_reservation)
        c.feed(at(10, 1) + 10000, at(10, 1) + 30000, False)
        self.assertTrue(c.res().ghost_reservation)
        marked = c.res().when_marked_as_ghost_reservation
        c.feed(marked + 10000, marked + 2 * MIN, False)
        self.assertEqual(c.res().status, "active")
        c.feed(marked + 2 * MIN + 10000, marked + 2 * MIN + 10000, False)
        self.assertEqual(c.res().status, "cancelled_ghost")


def _clock_at_nine():
    from .helpers import FakeClock

    return FakeClock(at(9, 0))


def _iso(ms):
    from booking.clock import iso

    return iso(ms)


class _Scenario:
    """A running app with one reservation, and ways to move time and let the board report."""

    def __init__(self, test, s, alice, rid):
        self.test = test
        self.s = s
        self.alice = alice
        self.rid = rid

    def res(self):
        return self.s.app.storage.get_reservation(self.rid)

    def command(self):
        return self.s.call("GET", "/api/command").data

    def goto(self, when):
        """Move the clock to `when`, then tick (the loop runs every few seconds in real life)."""
        self.s.clock.t = when
        self.s.app.tick()

    def feed(self, from_, to, present, every=10000):
        """The board reports present/absent every 10 s from `from_` to `to` (as the loop would see it)."""
        t = from_
        while t <= to:
            self.s.clock.t = t
            cmd = self.command()
            if cmd["run"]:
                value = present(t) if callable(present) else present
                m = self.s.call("POST", "/api/measurement", {"epoch": cmd["epoch"], "step": (t - from_) // every, "t_ms": t - from_, "present": value})
                self.test.assertIs(m.data["accepted"], True)
            self.s.app.tick()
            t += every


class GhostTests(GhostTestsMixin, unittest.TestCase):
    storage_class = JsonFileStorage


class GhostTestsWithDetachedStorage(GhostTestsMixin, unittest.TestCase):
    storage_class = DetachedJsonStorage


if __name__ == "__main__":
    unittest.main()
