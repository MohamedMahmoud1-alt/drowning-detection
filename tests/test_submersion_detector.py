"""Geometry and per-swimmer bookkeeping in the Stage-3 state machine.

The tracker and the state machine need no GPU and no video, so everything here
runs on plain Python plus numpy. Importing ``submersion_detector`` does need
OpenCV (it is imported at module level for the water-ROI segmentation); the
module is skipped, not failed, when the image stack is absent.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

try:
    from submersion_detector import (
        SubmersionConfig,
        SubmersionDetector,
        SwimmerTrack,
        compute_iou,
        point_in_polygon,
    )
except ImportError as exc:                                     # pragma: no cover
    raise unittest.SkipTest(f"submersion_detector needs the image stack: {exc}")


class TestPointInPolygon(unittest.TestCase):
    def test_rectangle_contains_its_interior(self) -> None:
        rect = [(0.03, 0.08), (0.97, 0.08), (0.97, 0.96), (0.03, 0.96)]
        self.assertTrue(point_in_polygon(0.5, 0.5, rect))
        self.assertTrue(point_in_polygon(0.05, 0.10, rect))
        self.assertFalse(point_in_polygon(0.5, 0.02, rect))
        self.assertFalse(point_in_polygon(0.01, 0.5, rect))

    def test_triangle_contains_its_interior(self) -> None:
        """The crossing test needs a *signed* denominator.

        ``point_in_polygon`` divided by ``abs(yj - yi)``. For an edge that runs
        upward (yj < yi) that mirrors the intersection point about the edge's
        x, so the test reports the wrong answer. Axis-aligned rectangles hide
        it: horizontal edges never cross and vertical edges have xj == xi, so
        the numerator is zero either way. Every polygon produced by
        ``detect_pool_water_roi`` is a convex-hull approximation and is not
        axis-aligned, so auto-ROI mode was hit by this.
        """
        triangle = [(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)]
        for px, py in [(0.2, 0.2), (0.1, 0.1), (0.5, 0.4)]:
            self.assertTrue(point_in_polygon(px, py, triangle), f"({px}, {py}) is inside the triangle")
        for px, py in [(0.8, 0.8), (0.6, 0.6), (1.0, 1.0)]:
            self.assertFalse(point_in_polygon(px, py, triangle), f"({px}, {py}) is outside the triangle")

    def test_a_slanted_quadrilateral(self) -> None:
        # A pool seen at an angle: the far edge is narrower than the near edge.
        quad = [(0.30, 0.10), (0.70, 0.10), (0.95, 0.90), (0.05, 0.90)]
        self.assertTrue(point_in_polygon(0.50, 0.50, quad))
        self.assertTrue(point_in_polygon(0.50, 0.85, quad))
        self.assertFalse(point_in_polygon(0.50, 0.05, quad))
        self.assertFalse(point_in_polygon(0.02, 0.50, quad))

    def test_a_degenerate_polygon_keeps_everything(self) -> None:
        self.assertTrue(point_in_polygon(0.5, 0.5, [(0.0, 0.0), (1.0, 1.0)]))


class TestIou(unittest.TestCase):
    def test_identical_boxes(self) -> None:
        self.assertAlmostEqual(compute_iou((0, 0, 10, 10), (0, 0, 10, 10)), 1.0)

    def test_disjoint_boxes(self) -> None:
        self.assertEqual(compute_iou((0, 0, 10, 10), (20, 20, 30, 30)), 0.0)

    def test_half_overlap(self) -> None:
        self.assertAlmostEqual(compute_iou((0, 0, 10, 10), (5, 0, 15, 10)), 1 / 3)


class TestPeakDrownEma(unittest.TestCase):
    """``build_summary`` promised a peak and reported a final value."""

    def _detection(self, track_id: int, cls: int, box=(100, 100, 140, 160)) -> dict:
        x1, y1, x2, y2 = box
        return {
            "track_id": track_id, "class_id": cls, "class_name": "drown" if cls else "swim",
            "confidence": 0.5, "x1": x1, "y1": y1, "x2": x2, "y2": y2,
            "cx": (x1 + x2) / 2.0, "cy": (y1 + y2) / 2.0,
        }

    def test_peak_is_kept_after_the_ema_decays(self) -> None:
        cfg = SubmersionConfig(fps=30.0, frame_width=1280, frame_height=720, ema_alpha=0.5)
        det = SubmersionDetector(cfg)
        for frame in range(6):
            det.step(frame, [self._detection(1, 1)], frame / 30.0)
        peak_at_six = det.tracks[1].drown_ema
        for frame in range(6, 16):
            det.step(frame, [self._detection(1, 0)], frame / 30.0)

        swimmer = det.build_summary()["swimmers"][0]
        self.assertGreater(peak_at_six, 0.9)
        self.assertLess(det.tracks[1].drown_ema, 0.1, "the EMA should have decayed")
        self.assertAlmostEqual(swimmer["peak_drown_ema"], peak_at_six, places=3)
        self.assertAlmostEqual(swimmer["final_drown_ema"], det.tracks[1].drown_ema, places=3)


if __name__ == "__main__":
    unittest.main()
