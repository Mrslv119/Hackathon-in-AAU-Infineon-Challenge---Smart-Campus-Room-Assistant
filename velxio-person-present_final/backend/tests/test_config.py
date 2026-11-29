import unittest

from booking.config import Config, load_config
from booking.storage import JsonFileStorage, create_storage


class ConfigTests(unittest.TestCase):
    def test_defaults_and_environment(self):
        c = load_config({})
        self.assertEqual([c.port, c.host, c.storage, c.ghost_window_minutes, c.ghost_cancel_minutes, c.occupancy_threshold, c.cancel_threshold],
                         [8080, "127.0.0.1", "json", 15, 5, 0.4, 0.1])
        c = load_config({"PORT": "9000", "BIND_HOST": "0.0.0.0", "GHOST_WINDOW_MINUTES": "0.5", "MIN_DETECTIONS": "7", "STORAGE": "JSON",
                         "LOGIN_ATTEMPTS": "nonsense", "HOST": "my-machine"})
        self.assertEqual([c.port, c.host, c.ghost_window_minutes, c.min_detections, c.storage, c.login_attempts], [9000, "0.0.0.0", 0.5, 7, "json", 5])

    def test_the_storage_is_chosen_by_a_setting(self):
        storage = create_storage(Config(storage="json", data_file=""))
        self.assertIsInstance(storage, JsonFileStorage)
        with self.assertRaises(RuntimeError) as caught:
            create_storage(Config(storage="postgres"))
        self.assertIn("not implemented yet", str(caught.exception))
        with self.assertRaises(RuntimeError):
            create_storage(Config(storage="oracle"))


if __name__ == "__main__":
    unittest.main()
