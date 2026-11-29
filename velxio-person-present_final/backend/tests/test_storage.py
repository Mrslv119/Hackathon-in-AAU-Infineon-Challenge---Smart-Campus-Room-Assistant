"""The Storage contract: what every storage (the JSON file now, PostgreSQL later) must do.

To test a new storage, add a class like the ones at the bottom: derive from StorageContract and
unittest.TestCase and return a fresh, empty storage from new_storage().
"""
import os
import tempfile
import unittest

from booking.model import (
    ACTIVE, CANCELLED, COMPLETED, Board, Detection, Equipment, LostItem, LostItemRequest, Reservation, Room,
)
from booking.storage.json_file import DETECTION_KEEP_MS, JsonFileStorage

from .helpers import DetachedJsonStorage

SEED = {
    "rooms": [{"id": "A-1", "capacity": 20, "staff": ["u-1"]}, {"id": "B-2", "capacity": 30}],
    "equipment": [{"id": "EQ-1", "name": "Projector", "inventoryNumber": "INV-1"}],
    "boards": {"default": "A-1"},
}
CAMPUS = [
    {"id": "u-1", "name": "Una", "email": "una@example", "role": "staff", "matrikelnummer": None},
    {"id": "u-2", "name": "Uli", "email": "uli@example", "role": "student", "matrikelnummer": "42"},
]


def reservation(id, resource="A-1", start=1000, end=2000, requester="u-2", **kwargs):
    return Reservation(id=id, requester_id=requester, resource_id=resource, date_n_time_start=start, date_n_time_end=end, created_at=1, **kwargs)


class StorageContract:
    def new_storage(self):
        raise NotImplementedError

    def setUp(self):
        self.storage = self.new_storage()
        self.addCleanup(self.storage.close)
        self.storage.ensure_seed(SEED, CAMPUS)

    # ---- seed, callers, resources ----

    def test_the_seed_creates_rooms_equipment_boards_and_callers_once(self):
        s = self.storage
        self.assertEqual([r.id for r in s.list_resources()], ["A-1", "B-2", "EQ-1"])
        room = s.get_resource("A-1")
        self.assertIsInstance(room, Room)
        self.assertEqual([room.number_of_seats, room.staff_members], [20, ["u-1"]])
        equipment = s.get_resource("EQ-1")
        self.assertIsInstance(equipment, Equipment)
        self.assertEqual([equipment.name, equipment.inventory_number], ["Projector", "INV-1"])
        self.assertIsNone(s.get_resource("nope"))
        self.assertEqual([[b.id, b.room_id, b.epoch, b.override] for b in s.list_boards()], [["default", "A-1", 0, "auto"]])
        self.assertEqual(s.get_caller("u-2").name, "Uli")
        s.ensure_seed(SEED, CAMPUS)  # again: nothing is duplicated or overwritten
        self.assertEqual(len(s.list_resources()), 3)
        self.assertEqual(len(s.list_boards()), 1)

    def test_upsert_caller_adds_or_updates(self):
        s = self.storage
        caller = s.upsert_caller({"id": "u-3", "name": "Ula", "email": "", "role": "student", "matrikelnummer": None})
        self.assertEqual([caller.id, caller.name, caller.is_staff], ["u-3", "Ula", False])
        s.upsert_caller({"id": "u-3", "name": "Ula B", "email": "b@example", "role": "staff", "matrikelnummer": "7"})
        again = s.get_caller("u-3")
        self.assertEqual([again.name, again.email, again.role, again.matrikelnummer], ["Ula B", "b@example", "staff", "7"])
        self.assertIsNone(s.get_caller("u-404"))

    def test_next_id_is_unique_and_url_safe(self):
        ids = {self.storage.next_id("RES") for _ in range(200)}
        self.assertEqual(len(ids), 200)
        for value in ids:
            self.assertRegex(value, r"^RES-[A-Za-z0-9_-]+$")

    # ---- reservations ----

    def test_reservations_are_stored_changed_and_found(self):
        s = self.storage
        s.add_reservation(reservation("R1"))
        r = s.get_reservation("R1")
        self.assertEqual([r.status, r.ghost_reservation, r.seats, r.dismissed, r.monitor_from], [ACTIVE, False, None, False, None])
        r.ghost_reservation = True
        r.when_marked_as_ghost_reservation = 1500
        r.monitor_from = 1200
        r.seats = 3
        r.status = CANCELLED
        r.cancelled_at = 1600
        r.dismissed = True
        s.save_reservation(r)
        back = s.get_reservation("R1")
        self.assertEqual([back.ghost_reservation, back.when_marked_as_ghost_reservation, back.monitor_from, back.seats, back.status, back.cancelled_at, back.dismissed],
                         [True, 1500, 1200, 3, CANCELLED, 1600, True])
        self.assertIsNone(s.get_reservation("nope"))

    def test_a_saved_change_is_there_afterwards(self):
        s = self.storage
        s.add_reservation(reservation("R1"))
        r = s.get_reservation("R1")
        r.status = COMPLETED
        s.save_reservation(r)
        self.assertEqual(s.get_reservation("R1").status, COMPLETED)

    def test_active_reservations_of_a_resource_with_and_without_a_period(self):
        s = self.storage
        s.add_reservation(reservation("R1", start=1000, end=2000))
        s.add_reservation(reservation("R2", start=3000, end=4000))
        s.add_reservation(reservation("R3", resource="B-2", start=1000, end=2000))
        done = reservation("R4", start=5000, end=6000)
        done.status = COMPLETED
        s.add_reservation(done)
        self.assertEqual([r.id for r in s.active_reservations("A-1")], ["R1", "R2"])  # in the order they were made
        self.assertEqual([r.id for r in s.active_reservations("A-1", 1500, 3500)], ["R1", "R2"])
        self.assertEqual([r.id for r in s.active_reservations("A-1", 2000, 3000)], [])  # the end is exclusive
        self.assertEqual([r.id for r in s.active_reservations("A-1", 1999, 3001)], ["R1", "R2"])
        self.assertEqual([r.id for r in s.active_reservations("A-1", 0, 1000)], [])
        self.assertEqual([r.id for r in s.active_reservations("B-2")], ["R3"])
        r = s.get_reservation("R1")
        r.status = CANCELLED
        s.save_reservation(r)
        self.assertEqual([x.id for x in s.active_reservations("A-1")], ["R2"])

    def test_reservations_of_a_caller_whatever_their_status(self):
        s = self.storage
        s.add_reservation(reservation("R1", requester="u-2"))
        s.add_reservation(reservation("R2", requester="u-1", start=3000, end=4000))
        done = reservation("R3", requester="u-2", start=5000, end=6000)
        done.status = COMPLETED
        s.add_reservation(done)
        self.assertEqual([r.id for r in s.reservations_of_caller("u-2")], ["R1", "R3"])
        self.assertEqual([r.id for r in s.reservations_of_caller("u-1")], ["R2"])
        self.assertEqual(s.reservations_of_caller("u-9"), [])

    # ---- detections ----

    def test_detection_average_counts_both_ends(self):
        s = self.storage
        self.assertEqual(s.detection_average("A-1", 0, 10**12), (0, None))
        for t, v in ((1000, 1), (2000, 0), (3000, 0), (4000, 1)):
            s.add_detection("A-1", Detection(v, t))
        s.add_detection("B-2", Detection(1, 2500))
        self.assertEqual(s.detection_average("A-1", 1000, 4000), (4, 0.5))
        self.assertEqual(s.detection_average("A-1", 2000, 3000), (2, 0.0))
        self.assertEqual(s.detection_average("A-1", 1001, 1999), (0, None))
        self.assertEqual(s.detection_average("B-2", 0, 10**12), (1, 1.0))

    def test_latest_detections_newest_n_oldest_first(self):
        s = self.storage
        for t in range(1, 8):
            s.add_detection("A-1", Detection(t % 2, t * 1000))
        self.assertEqual([d.date_n_time_detection for d in s.latest_detections("A-1", 3)], [5000, 6000, 7000])
        self.assertEqual(len(s.latest_detections("A-1", 100)), 7)
        self.assertEqual(s.latest_detections("B-2", 5), [])

    def test_detections_older_than_two_hours_may_be_dropped_but_recent_ones_stay(self):
        s = self.storage
        s.add_detection("A-1", Detection(1, 1000))
        s.add_detection("A-1", Detection(0, 1000 + DETECTION_KEEP_MS + 5000))
        samples, _ = s.detection_average("A-1", 1000 + DETECTION_KEEP_MS - 1000, 1000 + DETECTION_KEEP_MS + 5000)
        self.assertEqual(samples, 1)  # the new one is always there

    # ---- lost and found ----

    def test_lost_items_and_requests(self):
        s = self.storage
        s.add_lost_item(LostItem(id="L1", name="Found in A-1", founder_id="u-2", where_was_found="A-1", date_of_found="2030-06-10",
                                 description="umbrella", time_of_found="09:30", staff_members=["u-1"], created_at=5))
        s.add_lost_item_request(LostItemRequest(id="Q1", name="Lost in A-1", requester_id="u-2", where_was_lost="A-1",
                                                date_of_loss="2030-06-09", description="my umbrella", created_at=6))
        item = s.get_lost_item("L1")
        self.assertEqual([item.status, item.time_of_found, item.staff_members, item.receiver_id], ["Lost", "09:30", ["u-1"], None])
        s.add_lost_item_request(LostItemRequest(id="Q2", name="Lost in B-2", requester_id="u-1", where_was_lost="B-2",
                                                date_of_loss="2030-06-09", description="keys", created_at=7))
        self.assertEqual([q.id for q in s.lost_item_requests_of_caller("u-2")], ["Q1"])
        self.assertEqual([q.id for q in s.lost_item_requests_of_caller("u-1")], ["Q2"])
        self.assertEqual(s.lost_item_requests_of_caller("u-9"), [])
        q2 = s.get_lost_item_request("Q2")
        self.assertEqual([q2.status, q2.dismissed, q2.is_found], ["open", False, False])
        q2.status = "cancelled"
        q2.dismissed = True
        s.save_lost_item_request(q2)
        q2 = s.get_lost_item_request("Q2")
        self.assertEqual([q2.status, q2.dismissed], ["cancelled", True])
        item.status = "Returned"
        item.receiver_id = "u-2"
        item.date_of_return = 99
        item.corresponding_request_id = "Q1"
        s.save_lost_item(item)
        request = s.get_lost_item_request("Q1")
        request.lost_item_id = "L1"
        s.save_lost_item_request(request)
        back = s.get_lost_item("L1")
        self.assertEqual([back.status, back.receiver_id, back.date_of_return, back.corresponding_request_id], ["Returned", "u-2", 99, "Q1"])
        self.assertEqual(s.get_lost_item_request("Q1").lost_item_id, "L1")
        self.assertEqual([i.id for i in s.list_lost_items()], ["L1"])
        self.assertEqual([q.id for q in s.list_lost_item_requests()], ["Q1", "Q2"])
        self.assertTrue(s.get_lost_item_request("Q1").is_found)
        self.assertIsNone(s.get_lost_item("nope"))
        self.assertIsNone(s.get_lost_item_request("nope"))

    # ---- boards ----

    def test_boards_are_created_on_demand_and_saved(self):
        s = self.storage
        board = s.get_board("spare-1")
        self.assertEqual([board.room_id, board.epoch, board.override], [None, 0, "auto"])
        board.room_id = "B-2"
        board.epoch = 3
        board.override = "on"
        s.save_board(board)
        back = s.get_board("spare-1")
        self.assertEqual([back.room_id, back.epoch, back.override], ["B-2", 3, "on"])
        self.assertEqual([b.id for b in s.list_boards()], ["default", "spare-1"])

    def test_a_transaction_can_be_nested(self):
        with self.storage.transaction():
            with self.storage.transaction():
                self.storage.add_reservation(reservation("R1"))
        self.assertIsNotNone(self.storage.get_reservation("R1"))


class JsonFileStorageTests(StorageContract, unittest.TestCase):
    def new_storage(self):
        return JsonFileStorage(os.path.join(tempfile.mkdtemp(prefix="booking-storage-"), "state.json"))


class DetachedJsonStorageTests(StorageContract, unittest.TestCase):
    def new_storage(self):
        return DetachedJsonStorage(os.path.join(tempfile.mkdtemp(prefix="booking-storage-"), "state.json"))


class JsonFilePersistenceTests(unittest.TestCase):
    """What only a file storage promises: what was saved is there after a restart."""

    def test_everything_but_detections_survives_a_restart(self):
        file = os.path.join(tempfile.mkdtemp(prefix="booking-storage-"), "state.json")
        first = JsonFileStorage(file)
        first.ensure_seed(SEED, CAMPUS)
        first.add_reservation(reservation("R1", ghost_reservation=True, when_marked_as_ghost_reservation=1500, monitor_from=1200))
        first.add_lost_item(LostItem(id="L1", name="n", founder_id="u-2", where_was_found="A-1", date_of_found="2030-06-10", description="d"))
        first.add_lost_item_request(LostItemRequest(id="Q1", name="n", requester_id="u-2", where_was_lost="A-1", date_of_loss="2030-06-10",
                                                    description="d", status="cancelled", dismissed=True))
        first.save_board(Board(id="default", room_id="B-2", epoch=4, override="off"))
        first.add_detection("A-1", Detection(1, 1000))
        counter_before = first.next_id("X")
        first.close()

        second = JsonFileStorage(file)
        second.ensure_seed(SEED, CAMPUS)  # an existing state is not replaced by the seed
        r = second.get_reservation("R1")
        self.assertEqual([r.ghost_reservation, r.when_marked_as_ghost_reservation, r.monitor_from], [True, 1500, 1200])
        self.assertEqual([x.id for x in second.list_lost_items()], ["L1"])
        self.assertEqual([x.id for x in second.list_lost_item_requests()], ["Q1"])
        self.assertEqual([second.get_lost_item_request("Q1").status, second.get_lost_item_request("Q1").dismissed], ["cancelled", True])
        board = second.get_board("default")
        self.assertEqual([board.room_id, board.epoch, board.override], ["B-2", 4, "off"])
        self.assertEqual(second.detection_average("A-1", 0, 10**12), (0, None))  # detections are not kept
        self.assertNotEqual(second.next_id("X"), counter_before)
        second.close()

    def test_a_broken_file_is_reported_clearly(self):
        file = os.path.join(tempfile.mkdtemp(prefix="booking-storage-"), "state.json")
        with open(file, "w", encoding="utf-8") as handle:
            handle.write("{ not json")
        with self.assertRaises(RuntimeError) as caught:
            JsonFileStorage(file)
        self.assertIn("Cannot read", str(caught.exception))
        self.assertIn("delete it", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
