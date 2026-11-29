"""The booking API through HTTP: the "Reservation scenario", login, lost and found, persistence.

Every test runs twice: with the JSON-file storage as it is, and with DetachedJsonStorage, which hands
out copies like a database does (so a forgotten save_*() call shows up as a failure)."""
import json
import unittest

from booking.app import BookingApp, Request
from booking.clock import iso
from booking.storage.json_file import JsonFileStorage

from .helpers import DetachedJsonStorage, FakeClock, at, start_app

MIN = 60000


class ApiTestsMixin:
    storage_class = JsonFileStorage

    def start(self, env=None, **kwargs):
        running = start_app(env, storage_class=self.storage_class, **kwargs)
        self.addCleanup(running.stop)
        return running

    def test_login_search_reserve_cancel(self):
        """The "Reservation scenario" from the diagram, through the HTTP API."""
        s = self.start()

        # Everything needs a login.
        self.assertEqual(s.call("GET", "/api/resources").status, 401)
        self.assertEqual(s.call("POST", "/api/reservations", {"resourceId": "A-101"}).status, 401)

        alice = s.login("alice")
        bob = s.login("bob")

        r = s.call("GET", "/api/resources?date=2030-06-10", token=alice)
        self.assertEqual(r.status, 200)
        self.assertEqual(r.data["opening"], "07:00")
        self.assertEqual(r.data["closing"], "00:00")
        self.assertEqual(r.data["maxMinutes"], 240)
        rooms = [x for x in r.data["resources"] if x["type"] == "room"]
        self.assertEqual([x["id"] for x in rooms], ["A-101", "B-204", "C-105", "D-310", "E-212", "F-103"])
        self.assertEqual(rooms[0]["capacity"], 24)
        self.assertIs(rooms[0]["hasSensor"], True)  # the default board stands in A-101
        self.assertIs(rooms[1]["hasSensor"], False)
        self.assertEqual(rooms[0]["staffMembers"], ["Carol Staff"])

        r = s.call("POST", "/api/reservations", {"resourceId": "A-101", "date": "2030-06-10", "from": "11:00", "till": "13:00", "seats": 10}, alice)
        self.assertEqual(r.status, 201)
        reservation = r.data["reservation"]
        self.assertEqual([reservation[k] for k in ("resourceId", "date", "from", "till", "status", "ghostReservation")],
                         ["A-101", "2030-06-10", "11:00", "13:00", "active", False])
        self.assertIs(reservation["monitoring"]["sensor"], True)

        # Others see only the busy time, never who booked.
        r = s.call("GET", "/api/resources?date=2030-06-10", token=bob)
        self.assertEqual(r.data["resources"][0]["busy"], [{"from": "11:00", "till": "13:00"}])
        self.assertNotIn("Alice", json.dumps(r.data))
        r = s.call("GET", "/api/resources?date=2030-06-11", token=bob)
        self.assertEqual(r.data["resources"][0]["busy"], [])

        # A conflicting booking is refused, an adjacent one is fine.
        r = s.call("POST", "/api/reservations", {"resourceId": "A-101", "date": "2030-06-10", "from": "12:00", "till": "14:00"}, bob)
        self.assertEqual([r.status, r.data["code"]], [409, "reserved"])
        r = s.call("POST", "/api/reservations", {"resourceId": "A-101", "date": "2030-06-10", "from": "13:00", "till": "14:00"}, bob)
        self.assertEqual(r.status, 201)

        r = s.call("GET", "/api/me/reservations", token=alice)
        self.assertEqual([x["from"] for x in r.data["reservations"]], ["11:00"])

        # Only the owner (or staff) cancels.
        rid = reservation["id"]
        r = s.call("DELETE", f"/api/reservations/{rid}", token=bob)
        self.assertEqual([r.status, r.data["code"]], [403, "not_yours"])
        r = s.call("DELETE", f"/api/reservations/{rid}", token=alice)
        self.assertEqual([r.status, r.data["reservation"]["status"]], [200, "cancelled"])
        r = s.call("DELETE", f"/api/reservations/{rid}", token=alice)
        self.assertEqual([r.status, r.data["code"]], [409, "not_active"])
        r = s.call("GET", "/api/resources?date=2030-06-10", token=bob)
        self.assertEqual(r.data["resources"][0]["busy"], [{"from": "13:00", "till": "14:00"}])  # alice's time is free again

        # The cancelled reservation stays in the list (marked as cancelled) until its owner deletes it.
        r = s.call("GET", "/api/me/reservations", token=alice)
        self.assertEqual([[x["id"], x["status"]] for x in r.data["reservations"]], [[rid, "cancelled"]])
        r = s.call("DELETE", f"/api/me/reservations/{rid}", token=bob)
        self.assertEqual([r.status, r.data["code"]], [403, "not_yours"])
        r = s.call("DELETE", f"/api/me/reservations/{rid}", token=alice)
        self.assertEqual(r.status, 200)
        r = s.call("GET", "/api/me/reservations", token=alice)
        self.assertEqual(len(r.data["reservations"]), 0)
        r = s.call("DELETE", "/api/me/reservations/RES-unknown", token=alice)
        self.assertEqual([r.status, r.data["code"]], [404, "unknown_reservation"])
        self.assertEqual(s.app.storage.get_reservation(rid).status, "cancelled")  # the record itself is kept

        # Only a cancelled reservation can be deleted from the list, not an active one.
        active = s.call("POST", "/api/reservations", {"resourceId": "B-204", "date": "2030-06-10", "from": "15:00", "till": "16:00"}, alice).data["reservation"]
        r = s.call("DELETE", f"/api/me/reservations/{active['id']}", token=alice)
        self.assertEqual([r.status, r.data["code"]], [409, "not_cancelled"])

    def test_rooms_are_open_until_midnight(self):
        s = self.start()
        alice = s.login("alice")

        def book(room, **body):
            return s.call("POST", "/api/reservations", {"resourceId": room, "date": "2030-06-11", **body}, alice)

        r = book("B-204", **{"from": "21:00", "till": "22:30"})  # it used to close at 22:00
        self.assertEqual(r.status, 201)
        r = book("B-204", **{"from": "22:30", "till": "24:00"})
        self.assertEqual([r.status, r.data["reservation"]["from"], r.data["reservation"]["till"]], [201, "22:30", "24:00"])
        self.assertEqual(r.data["reservation"]["date"], "2030-06-11")

        # The midnight reservation shows as busy until the end of its day, and not on the next day.
        busy = s.call("GET", "/api/resources?date=2030-06-11", token=alice).data["resources"][1]["busy"]
        self.assertEqual(busy, [{"from": "21:00", "till": "22:30"}, {"from": "22:30", "till": "24:00"}])
        busy = s.call("GET", "/api/resources?date=2030-06-12", token=alice).data["resources"][1]["busy"]
        self.assertEqual(busy, [])

        # Another one that ends at midnight can still start at 07:00 the next morning.
        r = book("B-204", date="2030-06-12", **{"from": "07:00", "till": "08:00"})
        self.assertEqual(r.status, 201)

        # The closing time can be set: CLOSE_TIME=22:00 is the old behaviour, and 24:00 means midnight too.
        s2 = self.start({"CLOSE_TIME": "22:00"})
        alice2 = s2.login("alice")
        body = {"resourceId": "B-204", "date": "2030-06-11", "from": "21:00", "till": "22:30"}
        r = s2.call("POST", "/api/reservations", body, alice2)
        self.assertEqual([r.status, r.data["code"]], [400, "closed"])
        self.assertIn("07:00 and 22:00", r.data["error"])
        s3 = self.start({"CLOSE_TIME": "24:00"})
        r = s3.call("POST", "/api/reservations", {**body, "till": "24:00"}, s3.login("alice"))
        self.assertEqual(r.status, 201)

    def test_request_reservation_checks_in_the_order_of_the_scenario(self):
        s = self.start()
        alice = s.login("alice")

        def book(**body):
            return s.call("POST", "/api/reservations", {"resourceId": "B-204", "date": "2030-06-10", **body}, alice)

        def code(**body):
            r = book(**body)
            return [r.status, r.data.get("code")]

        self.assertEqual(code(**{"from": "12:00", "till": "11:00"}), [400, "invalid_times"])
        self.assertEqual(code(**{"from": "12:00", "till": "12:00"}), [400, "invalid_times"])
        self.assertEqual(code(**{"from": "xx", "till": "12:00"}), [400, "invalid_times"])
        self.assertEqual(code(date="2030-02-30", **{"from": "11:00", "till": "12:00"}), [400, "invalid_times"])
        self.assertEqual(code(**{"from": "09:00", "till": "09:30"}), [400, "in_the_past"])  # it is 10:00
        self.assertEqual(code(date="2030-06-11", **{"from": "06:30", "till": "08:00"}), [400, "closed"])
        self.assertEqual(code(date="2030-06-11", **{"from": "23:00", "till": "24:30"}), [400, "invalid_times"])
        self.assertEqual(code(date="2030-06-11", **{"from": "23:00", "till": "00:00"}), [400, "invalid_times"])  # the end of the day is 24:00
        self.assertEqual(code(**{"from": "10:30", "till": "15:00"}), [400, "too_long"])
        self.assertEqual(code(seats=31, **{"from": "10:30", "till": "12:00"}), [400, "seats"])
        self.assertEqual(code(seats=0, **{"from": "10:30", "till": "12:00"}), [400, "seats"])
        self.assertEqual(code(seats="many", **{"from": "10:30", "till": "12:00"}), [400, "seats"])
        self.assertEqual(code(resourceId="Z-999", **{"from": "10:30", "till": "12:00"}), [404, "unknown_resource"])

        # Boundaries that are allowed: exactly 4 hours, opening to closing times, the current minute.
        self.assertEqual(book(seats=30, **{"from": "10:00", "till": "14:00"}).status, 201)
        self.assertEqual(book(date="2030-06-11", **{"from": "07:00", "till": "11:00"}).status, 201)
        self.assertEqual(book(date="2030-06-11", **{"from": "18:00", "till": "22:00"}).status, 201)
        self.assertEqual(book(date="2030-06-11", **{"from": "22:00", "till": "24:00"}).status, 201)  # until midnight
        self.assertEqual(s.call("POST", "/api/reservations", {"resourceId": "C-105", "date": "2030-06-10", "from": "10:00", "till": "10:30"}, alice).status, 201)

        # The equipment can be booked for one at a time.
        def equip(**body):
            return s.call("POST", "/api/reservations", {"resourceId": "EQ-PROJ-01", "date": "2030-06-12", "from": "09:00", "till": "10:00", **body}, alice)

        self.assertEqual(equip(seats=2).data["code"], "seats")
        self.assertEqual(equip().status, 201)
        self.assertEqual(equip(**{"from": "09:30", "till": "10:30"}).data["code"], "reserved")

    def test_requests_must_come_from_the_application_as_json(self):
        s = self.start()
        alice = s.login("alice")
        body = json.dumps({"resourceId": "A-101", "date": "2030-06-10", "from": "11:00", "till": "12:00"})
        r = s.call("POST", "/api/reservations", body, alice, {"Content-Type": "text/plain"})
        self.assertEqual(r.status, 403)
        r = s.call("POST", "/api/reservations", body, alice, {"Origin": "http://evil.example"})
        self.assertEqual(r.status, 403)
        r = s.call("POST", "/api/reservations", body, alice, {"Origin": s.base})
        self.assertEqual(r.status, 201)
        r = s.call("POST", "/api/reservations", "not json", alice)
        self.assertEqual([r.status, r.data["code"]], [400, "bad_json"])
        r = s.call("POST", "/api/reservations", "[1, 2]", alice)
        self.assertEqual([r.status, r.data["code"]], [400, "bad_json"])
        r = s.call("POST", "/api/reservations", "x" * 5000, alice)
        self.assertEqual(r.status, 413)
        r = s.call("POST", "/api/reservations", "x" * 20000, alice)  # refused without being read
        self.assertEqual(r.status, 413)
        r = s.call("GET", "/api/nope", token=alice)
        self.assertEqual(r.status, 404)
        self.assertEqual(len(s.app.storage.reservations_of_caller("u-alice")), 1)

    def test_login_by_name_matrikelnummer_email_and_nfc_wrong_data_is_rejected_and_throttled(self):
        s = self.start()

        for name in ("alice", "ALICE", "1234567", "alice@campus.example"):
            r = s.call("POST", "/api/login", {"name": name, "password": "student123"})
            self.assertEqual(r.status, 200, name)
            self.assertEqual(r.data["caller"]["name"], "Alice Student")
            self.assertEqual(r.data["caller"]["role"], "student")
            self.assertNotIn("student123", json.dumps(r.data))
        r = s.call("POST", "/api/login/nfc", {"tag": "nfc-carol"})
        self.assertEqual([r.status, r.data["caller"]["role"]], [200, "staff"])
        token = r.data["token"]
        self.assertEqual(s.call("GET", "/api/me", token=token).data["caller"]["name"], "Carol Staff")
        self.assertEqual(s.call("POST", "/api/logout", {}, token).status, 200)
        self.assertEqual(s.call("GET", "/api/me", token=token).status, 401)

        r = s.call("POST", "/api/login/nfc", {"tag": "NFC-UNKNOWN"})
        self.assertEqual([r.status, r.data["code"]], [401, "rejected"])
        r = s.call("POST", "/api/login", {"name": "alice", "password": ""})
        self.assertEqual(r.status, 400)
        r = s.call("POST", "/api/login", {"name": "nobody", "password": "x"})
        unknown = r.data["error"]
        r = s.call("POST", "/api/login", {"name": "bob", "password": "wrong"})
        self.assertEqual(r.data["error"], unknown)  # an unknown account and a wrong password look the same

        for _ in range(4):
            s.call("POST", "/api/login", {"name": "bob", "password": "wrong"})
        r = s.call("POST", "/api/login", {"name": "bob", "password": "student123"})
        self.assertEqual([r.status, r.data["code"]], [429, "too_many_attempts"])
        s.clock.minutes(6)
        self.assertEqual(s.call("POST", "/api/login", {"name": "bob", "password": "student123"}).status, 200)

        # Sessions end after SESSION_HOURS without use.
        alice = s.login("alice")
        s.clock.advance(13 * 3600000)
        self.assertEqual(s.call("GET", "/api/me", token=alice).status, 401)

    def test_lost_and_found_report_request_return(self):
        s = self.start()
        alice, bob, carol = s.login("alice"), s.login("bob"), s.login("carol")

        r = s.call("POST", "/api/lost-items", {"roomId": "B-204", "dateOfFound": "2030-06-10", "description": " Blue umbrella "}, alice)
        self.assertEqual(r.status, 201)
        item = r.data["item"]
        self.assertEqual([item[k] for k in ("status", "roomId", "description", "receiver", "dateOfReturn", "founder")],
                         ["Lost", "B-204", "Blue umbrella", None, None, "Alice Student"])

        r = s.call("POST", "/api/lost-item-requests", {"roomId": "B-204", "dateOfLoss": "2030-06-09", "description": "my blue umbrella"}, bob)
        self.assertEqual(r.status, 201)
        request = r.data["request"]

        # The time of day is optional, and checked when given.
        self.assertIsNone(item["timeOfFound"])
        r = s.call("POST", "/api/lost-items", {"roomId": "B-204", "dateOfFound": "2030-06-10", "timeOfFound": "09:30", "description": "Scarf"}, alice)
        self.assertEqual([r.status, r.data["item"]["timeOfFound"]], [201, "09:30"])
        r = s.call("POST", "/api/lost-item-requests", {"roomId": "B-204", "dateOfLoss": "2030-06-09", "timeOfLoss": "14:05", "description": "my scarf"}, bob)
        self.assertEqual([r.status, r.data["request"]["timeOfLoss"]], [201, "14:05"])
        self.assertEqual(s.call("POST", "/api/lost-items", {"roomId": "B-204", "dateOfFound": "2030-06-10", "timeOfFound": "25:99", "description": "x"}, alice).status, 400)
        self.assertEqual(s.call("POST", "/api/lost-item-requests", {"roomId": "B-204", "dateOfLoss": "2030-06-09", "timeOfLoss": "noon", "description": "x"}, bob).status, 400)

        # Validation.
        self.assertEqual(s.call("POST", "/api/lost-items", {"roomId": "B-204", "dateOfFound": "2030-06-10", "description": "  "}, alice).status, 400)
        self.assertEqual(s.call("POST", "/api/lost-items", {"roomId": "Z-1", "dateOfFound": "2030-06-10", "description": "x"}, alice).status, 404)
        self.assertEqual(s.call("POST", "/api/lost-items", {"roomId": "B-204", "dateOfFound": "soon", "description": "x"}, alice).status, 400)
        self.assertEqual(s.call("POST", "/api/lost-items", {"roomId": "B-204", "dateOfFound": "2030-06-10", "description": "x" * 501}, alice).status, 400)

        # Who sees what.
        self.assertEqual(len(s.call("GET", "/api/lost-items", token=alice).data["items"]), 2)
        self.assertEqual(len(s.call("GET", "/api/lost-items", token=bob).data["items"]), 0)
        self.assertEqual(len(s.call("GET", "/api/lost-items", token=carol).data["items"]), 2)
        self.assertEqual(len(s.call("GET", "/api/lost-item-requests", token=bob).data["requests"]), 2)
        self.assertEqual(len(s.call("GET", "/api/lost-item-requests", token=alice).data["requests"]), 0)

        # Only staff record the return.
        iid = item["id"]
        r = s.call("POST", f"/api/lost-items/{iid}/return", {"requestId": request["id"]}, bob)
        self.assertEqual([r.status, r.data["code"]], [403, "staff_only"])
        r = s.call("POST", f"/api/lost-items/{iid}/return", {}, carol)
        self.assertEqual([r.status, r.data["code"]], [400, "receiver"])
        r = s.call("POST", f"/api/lost-items/{iid}/return", {"requestId": request["id"], "receiverId": "u-alice"}, carol)
        self.assertEqual([r.status, r.data["code"]], [400, "receiver"])
        r = s.call("POST", f"/api/lost-items/{iid}/return", {"requestId": request["id"]}, carol)
        self.assertEqual(r.status, 200)
        self.assertEqual([r.data["item"][k] for k in ("status", "receiver", "correspondingRequestId")], ["Returned", "Bob Student", request["id"]])
        self.assertTrue(r.data["item"]["dateOfReturn"])
        self.assertEqual(s.call("GET", "/api/lost-item-requests", token=bob).data["requests"][0]["lostItemId"], iid)
        self.assertTrue(s.app.lost_items.is_consistent(s.app.storage.list_lost_items()[0]))
        r = s.call("POST", f"/api/lost-items/{iid}/return", {"requestId": request["id"]}, carol)
        self.assertEqual([r.status, r.data["code"]], [409, "already_returned"])

    def test_my_lost_item_requests_cancel_and_delete_from_the_list(self):
        s = self.start()
        alice, bob, carol = s.login("alice"), s.login("bob"), s.login("carol")

        def ask(who, room, text):
            r = s.call("POST", "/api/lost-item-requests", {"roomId": room, "dateOfLoss": "2030-06-09", "timeOfLoss": "14:05", "description": text}, who)
            self.assertEqual(r.status, 201)
            self.assertEqual([r.data["request"]["status"], r.data["request"]["lostItemId"]], ["open", None])
            self.clock_tick(s)
            return r.data["request"]["id"]

        q1, q2 = ask(bob, "A-101", "umbrella"), ask(bob, "B-204", "scarf")
        qa = ask(alice, "A-101", "keys")

        # "My requests": only the caller's own, the newest first.
        mine = s.call("GET", "/api/me/lost-item-requests", token=bob).data["requests"]
        self.assertEqual([[q["id"], q["status"], q["roomId"]] for q in mine], [[q2, "open", "B-204"], [q1, "open", "A-101"]])
        self.assertTrue(mine[0]["createdAt"].endswith("Z"))
        self.assertEqual([q["id"] for q in s.call("GET", "/api/me/lost-item-requests", token=alice).data["requests"]], [qa])
        self.assertEqual([q["id"] for q in s.call("GET", "/api/me/lost-item-requests", token=carol).data["requests"]], [])  # staff: their own only
        self.assertEqual(s.call("GET", "/api/me/lost-item-requests").status, 401)

        # Only the owner cancels a request, once.
        r = s.call("DELETE", f"/api/lost-item-requests/{q1}", token=alice)
        self.assertEqual([r.status, r.data["code"]], [403, "not_yours"])
        r = s.call("DELETE", "/api/lost-item-requests/REQ-unknown", token=bob)
        self.assertEqual([r.status, r.data["code"]], [404, "unknown_request"])
        r = s.call("DELETE", f"/api/lost-item-requests/{q1}", token=bob)
        self.assertEqual([r.status, r.data["request"]["status"]], [200, "cancelled"])
        r = s.call("DELETE", f"/api/lost-item-requests/{q1}", token=bob)
        self.assertEqual([r.status, r.data["code"]], [409, "already_cancelled"])
        mine = s.call("GET", "/api/me/lost-item-requests", token=bob).data["requests"]
        self.assertEqual([[q["id"], q["status"]] for q in mine], [[q2, "open"], [q1, "cancelled"]])  # it stays in the list

        # A cancelled request cannot be matched with an item any more.
        item = s.call("POST", "/api/lost-items", {"roomId": "A-101", "dateOfFound": "2030-06-10", "description": "umbrella"}, alice).data["item"]
        r = s.call("POST", f"/api/lost-items/{item['id']}/return", {"requestId": q1}, carol)
        self.assertEqual([r.status, r.data["code"]], [409, "request_cancelled"])

        # Only a cancelled request can be deleted from the list, by its owner.
        r = s.call("DELETE", f"/api/me/lost-item-requests/{q2}", token=bob)
        self.assertEqual([r.status, r.data["code"]], [409, "not_cancelled"])
        r = s.call("DELETE", f"/api/me/lost-item-requests/{q1}", token=alice)
        self.assertEqual([r.status, r.data["code"]], [403, "not_yours"])
        r = s.call("DELETE", "/api/me/lost-item-requests/REQ-unknown", token=bob)
        self.assertEqual([r.status, r.data["code"]], [404, "unknown_request"])
        self.assertEqual(s.call("DELETE", f"/api/me/lost-item-requests/{q1}", token=bob).status, 200)
        self.assertEqual([q["id"] for q in s.call("GET", "/api/me/lost-item-requests", token=bob).data["requests"]], [q2])
        self.assertEqual(s.app.storage.get_lost_item_request(q1).status, "cancelled")  # the record is kept
        staff_view = {q["id"]: q["status"] for q in s.call("GET", "/api/lost-item-requests", token=carol).data["requests"]}
        self.assertEqual(staff_view, {q1: "cancelled", q2: "open", qa: "open"})  # staff still see everything
        self.assertEqual([q["id"] for q in s.call("GET", "/api/lost-item-requests", token=bob).data["requests"]], [q2])

        # When staff give the item back, the request is "found" and can no longer be cancelled.
        item2 = s.call("POST", "/api/lost-items", {"roomId": "B-204", "dateOfFound": "2030-06-10", "description": "scarf"}, alice).data["item"]
        self.assertEqual(s.call("POST", f"/api/lost-items/{item2['id']}/return", {"requestId": q2}, carol).status, 200)
        found = s.call("GET", "/api/me/lost-item-requests", token=bob).data["requests"][0]
        self.assertEqual([found["id"], found["status"], found["lostItemId"]], [q2, "found", item2["id"]])
        r = s.call("DELETE", f"/api/lost-item-requests/{q2}", token=bob)
        self.assertEqual([r.status, r.data["code"]], [409, "already_found"])
        r = s.call("DELETE", f"/api/me/lost-item-requests/{q2}", token=bob)
        self.assertEqual([r.status, r.data["code"]], [409, "not_cancelled"])

    @staticmethod
    def clock_tick(s):
        s.clock.advance(1000)  # requests made in the same millisecond would have no order

    def test_the_university_map_shows_free_reserved_and_ghost_rooms(self):
        s = self.start()  # it is 10:00
        alice = s.login("alice")
        self.assertEqual(s.call("GET", "/api/map").status, 401)

        m = s.call("GET", "/api/map", token=alice).data
        self.assertEqual([r["id"] for r in m["rooms"]], ["A-101", "B-204", "C-105", "D-310", "E-212", "F-103"])  # rooms, not equipment
        self.assertEqual([m["width"], m["height"]], [640, 300])
        self.assertEqual([m["corridors"][0]["name"]], ["Corridor"])
        a = m["rooms"][0]
        self.assertEqual([a["x"], a["y"], a["w"], a["h"], a["capacity"]], [10, 10, 190, 120, 24])
        for room in m["rooms"]:  # nothing is reserved: every room is free and shows no times
            self.assertEqual([room["status"], room["start"], room["end"], room["freeAt"]], ["free", None, None, None])

        def book(room, from_, till):
            r = s.call("POST", "/api/reservations", {"resourceId": room, "date": "2030-06-10", "from": from_, "till": till}, alice)
            self.assertEqual(r.status, 201, r.data)
            return r.data["reservation"]["id"]

        ghost_id = book("A-101", "10:00", "12:00")
        book("B-204", "10:00", "11:00")
        book("C-105", "11:00", "12:00")  # later today: still free now
        short_id = book("D-310", "10:00", "10:02")
        book("E-212", "10:00", "10:30")
        for rid, minutes_ago in ((ghost_id, 2), (short_id, 1)):
            r = s.app.storage.get_reservation(rid)
            r.ghost_reservation = True
            r.when_marked_as_ghost_reservation = s.clock.now() - minutes_ago * MIN
            s.app.storage.save_reservation(r)

        rooms = {r["id"]: r for r in s.call("GET", "/api/map", token=alice).data["rooms"]}
        self.assertEqual({k: v["status"] for k, v in rooms.items()},
                         {"A-101": "ghost", "B-204": "reserved", "C-105": "free", "D-310": "ghost", "E-212": "reserved", "F-103": "free"})
        # a reserved room shows its start and end, and nothing about when it becomes free
        self.assertEqual([rooms["B-204"]["start"], rooms["B-204"]["end"], rooms["B-204"]["freeAt"]], [iso(at(10, 0)), iso(at(11, 0)), None])
        # a ghost room also shows when it becomes free: the ghost loop cancels 5 minutes after the mark ...
        self.assertEqual([rooms["A-101"]["start"], rooms["A-101"]["end"], rooms["A-101"]["freeAt"]], [iso(at(10, 0)), iso(at(12, 0)), iso(at(10, 3))])
        # ... or the reservation ends first
        self.assertEqual([rooms["D-310"]["end"], rooms["D-310"]["freeAt"]], [iso(at(10, 2)), iso(at(10, 2))])
        self.assertEqual([rooms["C-105"]["start"], rooms["C-105"]["freeAt"]], [None, None])

        # Later the ghost room is cancelled and free again; the reserved one is over.
        s.clock.t = at(11, 30)
        s.app.tick()
        rooms = {r["id"]: r["status"] for r in s.call("GET", "/api/map", token=alice).data["rooms"]}
        self.assertEqual(rooms["B-204"], "free")
        self.assertEqual(rooms["C-105"], "reserved")

    def test_the_floor_plan_is_public_and_names_the_lost_and_found_room(self):
        s = self.start()
        r = s.call("GET", "/api/floor-plan")  # no login: it is shown after the automatic logout
        self.assertEqual(r.status, 200)
        plan = r.data
        self.assertEqual([plan["width"], plan["height"], plan["lostAndFoundRoom"]], [640, 300, "F-103"])
        self.assertEqual([x["id"] for x in plan["rooms"]], ["A-101", "B-204", "C-105", "D-310", "E-212", "F-103"])
        self.assertEqual({k: plan["rooms"][5][k] for k in ("x", "y", "w", "h")}, {"x": 440, "y": 170, "w": 190, "h": 120})
        self.assertEqual(plan["corridors"][0]["name"], "Corridor")
        self.assertNotIn("status", plan["rooms"][0])  # the live state is only in /api/map, which needs a login

    def test_data_survives_a_restart_including_the_ghost_mark_and_the_run_number(self):
        first = self.start({"GHOST_WINDOW_MINUTES": "15"})
        alice = first.login("alice")
        made = first.call("POST", "/api/reservations", {"resourceId": "A-101", "date": "2030-06-10", "from": "10:00", "till": "12:00"}, alice)
        rid = made.data["reservation"]["id"]
        first.app.tick()  # the reservation is in progress: the board is turned on
        self.assertEqual(first.app.storage.get_board("default").epoch, 1)
        stored = first.app.storage.get_reservation(rid)
        stored.ghost_reservation = True
        stored.when_marked_as_ghost_reservation = first.clock.now()
        stored.monitor_from = first.clock.now() - 1000
        monitor_from = stored.monitor_from
        first.app.storage.save_reservation(stored)
        first.stop()

        second = self.start({}, data_file=first.file)
        restored = second.app.storage.get_reservation(rid)
        self.assertTrue(restored.ghost_reservation)
        self.assertEqual(restored.monitor_from, monitor_from)
        self.assertEqual(len(second.app.storage.active_reservations("A-101")), 1)
        self.assertEqual(second.app.storage.get_board("default").epoch, 1)
        self.assertEqual(second.app.storage.get_board("default").room_id, "A-101")
        again = second.login("alice")
        self.assertTrue(second.call("GET", "/api/me/reservations", token=again).data["reservations"][0]["ghostReservation"])
        r = second.call("POST", "/api/reservations", {"resourceId": "A-101", "date": "2030-06-10", "from": "11:00", "till": "11:30"}, again)
        self.assertEqual(r.data["code"], "reserved")

    def test_a_state_file_written_by_the_node_version_still_loads(self):
        import os
        import tempfile

        file = os.path.join(tempfile.mkdtemp(prefix="booking-test-"), "state.json")
        start, end = at(11, 0), at(12, 0)
        state = {
            "version": 1,
            "callers": [{"id": "u-alice", "name": "Alice Student", "email": "alice@campus.example", "role": "student",
                         "matrikelnummer": "1234567", "userReservations": ["RES-old"], "userLostItemRequests": []}],
            "resources": [{"type": "room", "id": "A-101", "name": "A-101", "staffMembers": ["u-carol"], "inService": True, "numberOfSeats": 24},
                          {"type": "equipment", "id": "EQ-1", "name": "Projector", "staffMembers": [], "inService": True, "inventoryNumber": "INV-1"}],
            "reservations": [{"id": "RES-old", "requesterId": "u-alice", "resourceId": "A-101", "dateNTimeStart": start, "dateNTimeEnd": end,
                              "seats": 4, "createdAt": at(9, 0), "ghostReservation": True, "whenMarkedAsGhostReservation": at(11, 20),
                              "monitorFrom": None, "status": "active", "cancelledAt": None, "dismissed": False}],
            "lostItems": [], "lostItemRequests": [],
            "boards": [{"id": "default", "roomId": "A-101", "epoch": 7, "override": "auto"}],
            "counter": 12,
        }
        with open(file, "w", encoding="utf-8") as handle:
            json.dump(state, handle)
        s = self.start(data_file=file)
        self.assertEqual([r.id for r in s.app.storage.list_resources()], ["A-101", "EQ-1"])  # not replaced by the seed
        reservation = s.app.storage.get_reservation("RES-old")
        self.assertEqual([reservation.seats, reservation.ghost_reservation, reservation.when_marked_as_ghost_reservation], [4, True, at(11, 20)])
        self.assertEqual(s.app.storage.get_board("default").epoch, 7)
        self.assertEqual(s.app.storage.get_caller("u-alice").name, "Alice Student")
        self.assertIsNotNone(s.app.storage.get_caller("u-bob"))  # campus accounts that are missing are added
        s.stop()  # writes the state out again
        with open(file, "r", encoding="utf-8") as handle:
            written = json.load(handle)
        self.assertEqual(written["counter"], 12)
        self.assertEqual(written["reservations"][0]["dateNTimeStart"], start)

    def test_the_dashboard_only_endpoints_and_pages(self):
        s = self.start()
        r = s.call("GET", "/")
        self.assertEqual(r.status, 200)
        self.assertIn("default-src 'self'", r.headers.get("content-security-policy"))
        self.assertEqual(s.call("GET", "/sensor").status, 200)
        self.assertEqual(s.call("GET", "/../server.py").status, 404)
        r = s.call("GET", "/fonts/SourceSans3-Bold-latin.woff2")
        self.assertEqual([r.status, r.headers.get("content-type")], [200, "font/woff2"])
        for path in ("/fonts/missing.woff2", "/fonts/../server.py", "/fonts/OFL.txt"):
            self.assertEqual(s.call("GET", path).status, 404)
        r = s.call("GET", "/api/sensors")
        self.assertEqual([[b["id"], b["roomId"], b["running"]] for b in r.data["boards"]], [["default", "A-101", False]])
        r = s.call("PUT", "/api/sensors/default", {"roomId": "Z-9"})
        self.assertEqual(r.status, 400)
        r = s.call("PUT", "/api/sensors/default", {"override": "maybe"})
        self.assertEqual(r.status, 400)
        r = s.call("PUT", "/api/sensors/default", {"override": "on"})
        self.assertEqual([r.data["board"][k] for k in ("running", "epoch", "override")], [True, 1, "on"])
        r = s.call("PUT", "/api/sensors/default", '{"override":"off"}', headers={"Content-Type": "text/plain"})
        self.assertEqual(r.status, 403)

        # Not from this computer: refused.
        remote = Request("GET", "/api/sensors", client_ip="10.1.2.3")
        self.assertEqual(s.app.handle(remote).status, 403)
        remote = Request("PUT", "/api/sensors/default", headers={"content-type": "application/json"}, body=b'{"override":"off"}', client_ip="10.1.2.3")
        self.assertEqual(s.app.handle(remote).status, 403)


class ApiTests(ApiTestsMixin, unittest.TestCase):
    storage_class = JsonFileStorage


class ApiTestsWithDetachedStorage(ApiTestsMixin, unittest.TestCase):
    storage_class = DetachedJsonStorage


if __name__ == "__main__":
    unittest.main()
