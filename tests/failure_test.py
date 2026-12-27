"""Failure injection with synthetic data, no camera, monitor or network."""

import copy
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from presence_screen import brightness, models
from presence_screen.config import DEFAULTS
from presence_screen.controller import PresenceController
from presence_screen.distance import DistanceTracker
from presence_screen.recognizer import OwnerStore


class FailureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.path = self.folder / "state.json"

    def controller(self, owner):
        camera = Mock(open_error=None)
        camera.latest.return_value = None, 0
        return PresenceController(copy.deepcopy(DEFAULTS), camera, Mock(), dry_run=True,
                                  owner_store=owner, recognizer=Mock())

    def test_gamma_retry(self):
        ramp = list(range(0, 65536, 256)) * 3
        with patch.object(brightness, "read_ramp", return_value=ramp) as read, \
             patch.object(brightness, "write_ramp", return_value=True) as write:
            unit = brightness.Brightness(self.path)
            self.assertTrue(unit.start())
            unit.set(.5)
            write.return_value = False
            unit.stop()
            self.assertEqual(unit.factor, .5)
            self.assertTrue(self.path.exists())
            read.return_value = [1] * 768
            retry = brightness.Brightness(self.path)
            self.assertFalse(retry.start())
            self.assertEqual(json.loads(self.path.read_text())["ramp"], ramp)
            write.return_value = True
            read.return_value = ramp
            self.assertTrue(retry.start())
            write.assert_called_with(ramp)
            retry.stop()
            self.assertFalse(self.path.exists())

    def test_failed_forget(self):
        owner = OwnerStore(self.path)
        self.assertTrue(owner.save(np.ones(128)))
        c = self.controller(owner)
        with patch.object(Path, "unlink", side_effect=PermissionError):
            self.assertFalse(c.forget_owner())
        self.assertTrue(c._owner_required())
        self.assertIn("失败", c.enroll_result)
        self.assertTrue(OwnerStore(self.path).enrolled)
        self.assertTrue(c.forget_owner())
        self.assertFalse(owner.enrolled or self.path.exists())
        self.assertTrue(c.forget_owner())

    def test_invalid_features(self):
        owner = OwnerStore(self.path)
        for feature in (np.zeros(128), np.ones(127), np.full(128, np.nan), np.full(128, np.inf)):
            self.assertFalse(owner.save(feature))
        self.assertFalse(self.path.exists())

    def test_unreadable_owner_does_not_allow_stranger(self):
        self.path.write_text('{"feature":[0]}')
        owner = OwnerStore(self.path)
        c = self.controller(owner)
        self.assertFalse(owner.enrolled)
        self.assertFalse(c._owner_ok())
        self.assertTrue(c.forget_owner())
        self.assertTrue(c._owner_ok())

    def test_backup_write_failure_disables_dimming(self):
        with patch.object(brightness, "read_ramp", return_value=[1] * 768), \
             patch.object(brightness, "write_ramp") as write, \
             patch.object(Path, "replace", side_effect=PermissionError):
            unit = brightness.Brightness(self.path)
            self.assertFalse(unit.start())
            self.assertFalse(unit.set(.5))
            write.assert_not_called()

    def test_invalid_calibration(self):
        for data in ([], None, "str", {}, {"baseline_px": 120},
                     {"baseline_px": 120, "baseline_m": "bad"},
                     {"baseline_px": 120, "baseline_m": 4},
                     {"baseline_px": -120, "baseline_m": .7},
                     {"baseline_px": float("nan"), "baseline_m": .7}):
            with self.subTest(data=data):
                self.path.write_text(json.dumps(data))
                tracker = DistanceTracker(self.path)
                self.assertFalse(tracker.calibrated)
                self.assertIsNone(tracker.estimate(60))

    def test_atomic_save(self):
        owner = OwnerStore(self.path)
        owner.save(np.ones(128))
        tracker = DistanceTracker(self.folder / "distance.json")
        self.assertTrue(tracker.calibrate(120))
        with patch.object(Path, "replace", side_effect=PermissionError):
            self.assertFalse(tracker.calibrate(60))
            self.assertFalse(owner.save(np.full(128, 2)))
        self.assertEqual(tracker.estimate(60), 1.4)
        self.assertEqual(DistanceTracker(tracker.path).estimate(60), 1.4)
        self.assertEqual(owner.feature[0], 1)
        self.assertEqual(OwnerStore(self.path).feature[0], 1)
        self.assertEqual(len(list(self.folder.iterdir())), 2)

    def test_no_frame_deadline(self):
        for count in (0, 4):
            owner = OwnerStore(self.path)
            c = self.controller(owner)
            c.start_enroll()
            c._enroll_feats = [np.ones(128)] * count
            with patch("time.monotonic", return_value=c._enroll_until + 10):
                c._tick()
            self.assertFalse(c.enrolling)
            self.assertFalse(c._enroll_feats)
            self.assertEqual(owner.enrolled, count == 4)

    def test_corrupt_cache(self):
        data = b"test"
        model = models.Model("test.onnx", "", len(data), hashlib.sha256(data).hexdigest())
        target = self.folder / model.name
        target.write_bytes(data)
        self.assertFalse(models.missing(self.folder, [model]))
        target.write_bytes(b"fail")
        self.assertEqual(models.missing(self.folder, [model]), [model])

    def test_mid_download_cancel(self):
        response = io.BytesIO(bytes(130000))
        response.headers = {}
        model = models.Model("test.onnx", "https://example.invalid/", 130000, "")
        with patch("urllib.request.urlopen", return_value=response), self.assertRaises(models.DownloadError):
            models.download(model, self.folder, cancelled=lambda: response.tell() > 0)
        self.assertEqual(list(self.folder.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
