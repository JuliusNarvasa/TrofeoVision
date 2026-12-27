"""Unit tests for the live preview window's thread-safe handoff.

The window itself needs a display, so these tests exercise the
controller (the part the render thread and the tray thread touch) and
the pure zoom helpers, with a stub window standing in for the Tk one.
"""
from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from trofeo_vision import preview as preview_mod  # noqa: E402
from trofeo_vision.preview import (PreviewController, fit_zoom,  # noqa: E402
                                   step_zoom)


class _StubWindow:
    """Stands in for ``_PreviewWindow``: blocks until told to close."""

    instances: list = []

    def __init__(self, controller):
        self.controller = controller
        self.started = threading.Event()
        _StubWindow.instances.append(self)

    def run(self):
        self.started.set()
        self.controller._close_req.wait(5.0)


class TestZoomHelpers(unittest.TestCase):
    def test_fit_zoom_fits_both_axes(self):
        # 462×1920 buffer inside 231×960 → exactly half on both axes.
        self.assertAlmostEqual(fit_zoom(231, 960), 0.5)
        # Width-constrained case: width wins.
        self.assertAlmostEqual(fit_zoom(100, 1920), 100 / 462)
        # Height-constrained case: height wins.
        self.assertAlmostEqual(fit_zoom(462, 480), 0.25)

    def test_fit_zoom_tiny_area_does_not_divide_by_zero(self):
        self.assertGreater(fit_zoom(0, 0), 0)

    def test_step_zoom_walks_the_ladder(self):
        self.assertGreater(step_zoom(0.25, +1), 0.25)
        self.assertLess(step_zoom(0.25, -1), 0.25)
        # Clamped at both ends of the ladder.
        self.assertAlmostEqual(step_zoom(0.01, -1), preview_mod.ZOOM_LADDER[0])
        self.assertAlmostEqual(step_zoom(9.0, +1), preview_mod.ZOOM_LADDER[-1])


class TestPreviewController(unittest.TestCase):
    def setUp(self):
        _StubWindow.instances = []
        self._saved_window = preview_mod._PreviewWindow
        preview_mod._PreviewWindow = _StubWindow

    def tearDown(self):
        preview_mod._PreviewWindow = self._saved_window

    def test_publish_stores_image_and_bumps_seq(self):
        ctrl = PreviewController()
        self.assertEqual(ctrl.snapshot()["seq"], 0)
        img = object()
        ctrl.publish(img)
        snap = ctrl.snapshot()
        self.assertEqual(snap["seq"], 1)
        self.assertIs(snap["image"], img)
        ctrl.publish(img)
        self.assertEqual(ctrl.snapshot()["seq"], 2)

    def test_publish_ignores_none(self):
        ctrl = PreviewController()
        ctrl.publish(None)
        self.assertEqual(ctrl.snapshot()["seq"], 0)
        self.assertIsNone(ctrl.snapshot()["image"])

    def test_state_stats_fps_round_trip(self):
        ctrl = PreviewController()
        ctrl.publish_state("reconnecting", "device gone")
        ctrl.set_fps(2.0)

        class _Stats:
            bytes = 182_000
            duration_ms = 412.0

        ctrl.publish_stats(_Stats())
        snap = ctrl.snapshot()
        self.assertEqual(snap["state"], "reconnecting")
        self.assertEqual(snap["error"], "device gone")
        self.assertEqual(snap["fps"], 2.0)
        self.assertEqual(snap["stats"].bytes, 182_000)

    def test_toggle_opens_and_closes_the_window(self):
        ctrl = PreviewController()
        self.assertFalse(ctrl.is_open())
        ctrl.open_window()
        self.assertTrue(_StubWindow.instances[0].started.wait(2.0))
        self.assertTrue(ctrl.is_open())
        # A second open while open only raises the existing window.
        ctrl.open_window()
        self.assertEqual(len(_StubWindow.instances), 1)
        ctrl.close()
        deadline = time.time() + 3.0
        while ctrl.is_open() and time.time() < deadline:
            time.sleep(0.02)
        self.assertFalse(ctrl.is_open())
        ctrl.close()  # idempotent
        self.assertFalse(ctrl.is_open())

    def test_close_before_window_starts_skips_building_it(self):
        ctrl = PreviewController()
        ctrl.open_window()
        ctrl.close()  # flag set before the worker thread ran
        deadline = time.time() + 3.0
        while ctrl.is_open() and time.time() < deadline:
            time.sleep(0.02)
        self.assertFalse(ctrl.is_open())

    def test_concurrent_publishers_keep_seq_exact(self):
        ctrl = PreviewController()
        errors = []

        def worker():
            try:
                for _ in range(400):
                    ctrl.publish(object())
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(ctrl.snapshot()["seq"], 1600)


if __name__ == "__main__":
    unittest.main()