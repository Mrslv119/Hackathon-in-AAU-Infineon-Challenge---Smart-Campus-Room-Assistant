import os
import tempfile
import unittest

from booking.config import Config
from booking.floor_map import GAP, MARGIN, PER_ROW, ROOM_HEIGHT, ROOM_WIDTH, FloorMapService
from booking.storage.json_file import JsonFileStorage

SEED = {
    "rooms": [{"id": f"R-{n}", "capacity": 10} for n in range(1, 6)],
    "equipment": [{"id": "EQ-1", "name": "Projector"}],
}


class FloorMapTests(unittest.TestCase):
    def setUp(self):
        self.storage = JsonFileStorage(os.path.join(tempfile.mkdtemp(prefix="booking-map-"), "state.json"))
        self.addCleanup(self.storage.close)
        self.storage.ensure_seed(SEED, [])

    def test_rooms_that_are_not_on_the_plan_are_placed_below_it(self):
        layout = {"width": 640, "height": 300, "rooms": {"R-1": {"x": 10, "y": 10, "w": 190, "h": 120}}}
        m = FloorMapService(self.storage, Config(), layout).describe(0)
        by_id = {r["id"]: r for r in m["rooms"]}
        self.assertEqual([by_id["R-1"][k] for k in "xywh"], [10, 10, 190, 120])  # as drawn
        loose = [by_id[f"R-{n}"] for n in range(2, 6)]
        self.assertEqual([r["x"] for r in loose], [MARGIN + (i % PER_ROW) * (ROOM_WIDTH + GAP) for i in range(4)])
        self.assertTrue(all(r["y"] >= 10 + 120 + GAP for r in loose))  # below the room that is drawn
        self.assertGreater(loose[3]["y"], loose[0]["y"])  # a new row after three rooms
        for r in m["rooms"]:  # everything fits into the drawing, and nothing overlaps
            self.assertLessEqual(r["x"] + r["w"], m["width"])
            self.assertLessEqual(r["y"] + r["h"], m["height"])
        for i, a in enumerate(m["rooms"]):
            for b in m["rooms"][i + 1:]:
                apart = a["x"] + a["w"] <= b["x"] or b["x"] + b["w"] <= a["x"] or a["y"] + a["h"] <= b["y"] or b["y"] + b["h"] <= a["y"]
                self.assertTrue(apart, (a["id"], b["id"]))

    def test_without_a_plan_every_room_is_placed_automatically(self):
        m = FloorMapService(self.storage, Config(), None).describe(0)
        self.assertEqual([r["id"] for r in m["rooms"]], ["R-1", "R-2", "R-3", "R-4", "R-5"])  # not the equipment
        self.assertEqual([[r["x"], r["y"]] for r in m["rooms"][:3]], [[MARGIN + i * (ROOM_WIDTH + GAP), MARGIN] for i in range(3)])
        self.assertEqual(m["rooms"][3]["y"], MARGIN + ROOM_HEIGHT + GAP)
        self.assertEqual(m["corridors"], [])
        self.assertTrue(all(r["status"] == "free" for r in m["rooms"]))


    def test_the_floor_plan_has_the_places_and_the_lost_and_found_room_but_no_reservations(self):
        layout = {"width": 640, "height": 300, "rooms": {"R-1": {"x": 10, "y": 10, "w": 190, "h": 120}}}
        plan = FloorMapService(self.storage, Config(), layout, "R-2").floor_plan()
        self.assertEqual(plan["lostAndFoundRoom"], "R-2")
        self.assertEqual([r["id"] for r in plan["rooms"]], ["R-1", "R-2", "R-3", "R-4", "R-5"])
        self.assertEqual(set(plan["rooms"][0]), {"id", "name", "x", "y", "w", "h"})  # nothing about reservations
        self.assertEqual([plan["rooms"][0][k] for k in "xywh"], [10, 10, 190, 120])
        # a Lost and Found room that does not exist (or is only equipment, or is not set) is no room
        for wrong in ("R-99", "EQ-1", None):
            self.assertIsNone(FloorMapService(self.storage, Config(), layout, wrong).floor_plan()["lostAndFoundRoom"])


if __name__ == "__main__":
    unittest.main()
