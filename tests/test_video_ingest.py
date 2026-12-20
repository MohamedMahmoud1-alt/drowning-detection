"""The video ingest tool: its geometry, its planning and its refusals.

Every clip used here is generated in the test, so the suite needs no footage, no
GPU and no network. OpenCV is the only real dependency (the module imports it),
and the module is skipped rather than failed when the image stack is absent,
the same way ``test_submersion_detector`` handles it.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

try:
    import cv2

    import video_ingest
except ImportError as exc:                                     # pragma: no cover
    raise unittest.SkipTest(f"video_ingest needs OpenCV: {exc}")


class TestTimecode(unittest.TestCase):
    def test_seconds(self) -> None:
        self.assertEqual(video_ingest.parse_timecode("12.5"), 12.5)
        self.assertEqual(video_ingest.parse_timecode("0"), 0.0)

    def test_minutes_and_hours(self) -> None:
        self.assertEqual(video_ingest.parse_timecode("01:30"), 90.0)
        self.assertEqual(video_ingest.parse_timecode("01:02:03.5"), 3723.5)

    def test_a_bad_time_is_refused_with_a_reason(self) -> None:
        with self.assertRaises(video_ingest.IngestError) as caught:
            video_ingest.parse_timecode("1:2:3:4")
        self.assertEqual(caught.exception.reason, "bad_timecode")
        with self.assertRaises(video_ingest.IngestError):
            video_ingest.parse_timecode("soon")

    def test_a_negative_time_is_refused(self) -> None:
        with self.assertRaises(video_ingest.IngestError):
            video_ingest.parse_timecode("-5")


class TestSize(unittest.TestCase):
    def test_the_documented_form_parses(self) -> None:
        self.assertEqual(video_ingest.parse_size("1280x720"), (1280, 720))
        self.assertEqual(video_ingest.parse_size("640X360"), (640, 360))

    def test_a_size_without_an_x_is_refused(self) -> None:
        with self.assertRaises(video_ingest.IngestError) as caught:
            video_ingest.parse_size("1280")
        self.assertEqual(caught.exception.reason, "bad_size")

    def test_even_floors_and_never_returns_zero(self) -> None:
        self.assertEqual(video_ingest.even(641), 640)
        self.assertEqual(video_ingest.even(640), 640)
        self.assertEqual(video_ingest.even(1), 2)


class TestPolygon(unittest.TestCase):
    def test_a_normalised_rectangle_is_accepted(self) -> None:
        video_ingest.validate_polygon([(0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9)])

    def test_a_point_outside_the_frame_is_refused(self) -> None:
        with self.assertRaises(video_ingest.IngestError) as caught:
            video_ingest.validate_polygon([(0.1, 0.1), (1.2, 0.1), (0.9, 0.9)])
        self.assertEqual(caught.exception.reason, "roi_outside_frame")
        self.assertIn("point 2", caught.exception.message)

    def test_three_points_on_one_line_are_refused(self) -> None:
        with self.assertRaises(video_ingest.IngestError) as caught:
            video_ingest.validate_polygon([(0.0, 0.0), (0.5, 0.5), (1.0, 1.0)])
        self.assertEqual(caught.exception.reason, "degenerate_roi")

    def test_the_crop_box_is_the_polygon_bounding_box_in_pixels(self) -> None:
        box = video_ingest.crop_box_from_polygon(
            [(0.1, 0.1), (0.9, 0.1), (0.9, 0.5), (0.1, 0.5)], 1000, 500
        )
        self.assertEqual(box, (100, 50, 800, 200))

    def test_the_crop_box_stays_inside_the_frame(self) -> None:
        box = video_ingest.crop_box_from_polygon([(0.0, 0.0), (1.0, 0.0), (1.0, 1.0)], 640, 360)
        self.assertEqual(box, (0, 0, 640, 360))


class TestResizePlan(unittest.TestCase):
    def test_pad_keeps_the_aspect_ratio_and_adds_bars(self) -> None:
        plan = video_ingest.plan_resize(800, 200, 640, 360, "pad")
        self.assertEqual(plan.content_w, 640)
        self.assertEqual(plan.content_h, 160)
        self.assertEqual((plan.pad_x, plan.pad_y), (0, 100))
        self.assertTrue(plan.aspect_preserved)
        self.assertFalse(plan.upscale)

    def test_stretch_fills_the_frame_and_records_the_distortion(self) -> None:
        plan = video_ingest.plan_resize(400, 100, 640, 360, "stretch")
        self.assertEqual((plan.content_w, plan.content_h), (640, 360))
        self.assertEqual((plan.pad_x, plan.pad_y), (0, 0))
        self.assertFalse(plan.aspect_preserved)
        self.assertGreater(abs(plan.aspect_change_pct), 10.0)

    def test_a_matching_aspect_ratio_needs_no_bars(self) -> None:
        plan = video_ingest.plan_resize(1280, 720, 640, 360, "pad")
        self.assertEqual((plan.content_w, plan.content_h), (640, 360))
        self.assertEqual((plan.pad_x, plan.pad_y), (0, 0))

    def test_upscaling_is_reported_and_changes_the_interpolation(self) -> None:
        plan = video_ingest.plan_resize(320, 180, 640, 360, "pad")
        self.assertTrue(plan.upscale)
        self.assertEqual(plan.interpolation, "INTER_LINEAR")
        self.assertEqual(video_ingest.plan_resize(640, 360, 640, 360, "pad").interpolation, "INTER_AREA")


class TestFrameMap(unittest.TestCase):
    def test_downsampling_keeps_every_nth_frame(self) -> None:
        mapping = video_ingest.build_frame_map(0, 89, 30.0, 0.0, 3.0, 15.0)
        self.assertEqual(mapping, [0, 2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 22, 24, 26, 28,
                                   30, 32, 34, 36, 38, 40, 42, 44, 46, 48, 50, 52, 54, 56, 58,
                                   60, 62, 64, 66, 68, 70, 72, 74, 76, 78, 80, 82, 84, 86, 88])

    def test_upsampling_repeats_frames_instead_of_inventing_motion(self) -> None:
        """15 -> 30 FPS can only repeat frames; it must not interpolate new ones.

        Which slot a frame lands in is not fixed by nearest-neighbour rounding, so
        the test asserts the properties that matter: the right count, no source
        frame skipped, nothing out of order, and no frame used more than twice.
        """
        mapping = video_ingest.build_frame_map(0, 29, 15.0, 0.0, 2.0, 30.0)
        self.assertEqual(len(mapping), 60)
        self.assertEqual(mapping[0], 0)
        self.assertEqual(mapping[-1], 29)
        self.assertEqual(mapping, sorted(mapping))
        self.assertEqual(set(mapping), set(range(30)), "every source frame is still represented")
        runs = [len(list(group)) for _, group in __import__("itertools").groupby(mapping)]
        self.assertLessEqual(max(runs), 2)

    def test_a_trim_starts_the_output_timeline_at_the_first_kept_frame(self) -> None:
        mapping = video_ingest.build_frame_map(0, 89, 30.0, 1.0, 2.0, 30.0)
        self.assertEqual(mapping[0], 30)
        self.assertEqual(len(mapping), 30)

    def test_an_empty_span_selects_nothing(self) -> None:
        self.assertEqual(video_ingest.build_frame_map(0, 10, 30.0, 5.0, 5.0, 30.0), [])


class TestSegments(unittest.TestCase):
    def test_no_clip_length_means_one_output(self) -> None:
        segments = video_ingest.plan_segments(90, 30.0, 0.0, None, 0.0)
        self.assertEqual(len(segments), 1)
        self.assertEqual(segments[0].frames, 90)

    def test_clips_overlap_by_the_requested_amount(self) -> None:
        segments = video_ingest.plan_segments(90, 30.0, 0.0, 1.0, 0.5)
        self.assertEqual([(s.start_frame, s.end_frame) for s in segments],
                         [(0, 30), (15, 45), (30, 60), (45, 75), (60, 90)])
        self.assertEqual(segments[1].source_start_sec, 0.5)

    def test_the_last_clip_is_short_rather_than_padded(self) -> None:
        segments = video_ingest.plan_segments(100, 30.0, 0.0, 1.0, 0.0)
        self.assertEqual(segments[-1].frames, 10)

    def test_an_overlap_as_long_as_the_clip_is_refused(self) -> None:
        with self.assertRaises(video_ingest.IngestError) as caught:
            video_ingest.plan_segments(90, 30.0, 0.0, 2.0, 2.0)
        self.assertEqual(caught.exception.reason, "bad_overlap")


class TestVariableFrameRate(unittest.TestCase):
    def test_a_constant_rate_file_is_not_flagged(self) -> None:
        variable, worst = video_ingest.is_variable_frame_rate([1 / 30.0] * 20, 30.0)
        self.assertFalse(variable)
        self.assertAlmostEqual(worst, 0.0, places=6)

    def test_one_bad_gap_is_seek_noise_not_a_variable_rate(self) -> None:
        deltas = [1 / 30.0] * 19 + [0.5]
        variable, _ = video_ingest.is_variable_frame_rate(deltas, 30.0)
        self.assertFalse(variable, "a single outlier is 5% of the sample, below the 20% floor")

    def test_uneven_gaps_are_flagged(self) -> None:
        deltas = [0.01, 0.05, 0.02, 0.06, 0.01, 0.07, 0.03, 0.05]
        variable, worst = video_ingest.is_variable_frame_rate(deltas, 30.0)
        self.assertTrue(variable)
        self.assertGreater(worst, 0.02)


if __name__ == "__main__":
    unittest.main()


class IngestCase(unittest.TestCase):
    """A synthetic clip with four coloured quadrants, written once per class.

    The colours are the point: after a crop or a resize, the corner pixels say
    which part of the frame survived, so a geometry bug cannot pass by producing
    a file of the right size.
    """

    WIDTH, HEIGHT, FPS, FRAMES = 160, 120, 30, 90
    QUADRANTS = {                     # BGR
        "top_left": (0, 0, 220),      # red
        "top_right": (0, 200, 0),     # green
        "bottom_left": (220, 0, 0),   # blue
        "bottom_right": (240, 240, 240),
    }

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls._tmp.name)
        cls.clip = cls.root / "synthetic.mp4"
        writer = cv2.VideoWriter(str(cls.clip), cv2.VideoWriter_fourcc(*"mp4v"), cls.FPS,
                                 (cls.WIDTH, cls.HEIGHT))
        if not writer.isOpened():                              # pragma: no cover
            cls._tmp.cleanup()
            raise unittest.SkipTest("this OpenCV build cannot write mp4v")
        try:
            for index in range(cls.FRAMES):
                frame = np.zeros((cls.HEIGHT, cls.WIDTH, 3), dtype=np.uint8)
                half_w, half_h = cls.WIDTH // 2, cls.HEIGHT // 2
                for name, (b, g, r) in cls.QUADRANTS.items():
                    xs = slice(0, half_w) if name.endswith("left") else slice(half_w, cls.WIDTH)
                    ys = slice(0, half_h) if name.startswith("top") else slice(half_h, cls.HEIGHT)
                    frame[ys, xs] = (b, g, r)
                writer.write(frame)
        finally:
            writer.release()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def path_for(self, name: str) -> Path:
        """Where a run with this test's name writes, without touching what is there."""
        return self.root / name

    def out_dir(self, name: str) -> Path:
        path = self.root / name
        if path.exists():
            for item in path.iterdir():
                item.unlink()
            path.rmdir()
        return path

    def run_ingest(self, **kwargs) -> dict:
        name = self.id().rsplit(".", 1)[-1]
        options = video_ingest.IngestOptions(source=self.clip, out_dir=self.out_dir(name), **kwargs)
        plan = video_ingest.plan_ingest(options)
        return video_ingest.run_ingest(plan, quiet=True)

    def read_frames(self, path: Path) -> list:
        capture = cv2.VideoCapture(str(path))
        frames = []
        try:
            while True:
                ok, frame = capture.read()
                if not ok:
                    break
                frames.append(frame)
        finally:
            capture.release()
        return frames


class TestTransformations(IngestCase):
    def test_a_resize_produces_the_requested_size(self) -> None:
        manifest = self.run_ingest(size=(80, 60))
        frames = self.read_frames(Path(manifest["outputs"][0]["path"]))
        self.assertEqual(len(frames), self.FRAMES)
        self.assertEqual((frames[0].shape[1], frames[0].shape[0]), (80, 60))

    def test_the_frame_rate_is_resampled_to_the_target(self) -> None:
        manifest = self.run_ingest(target_fps=10.0)
        self.assertEqual(manifest["outputs"][0]["frames"], 30)
        self.assertEqual(manifest["outputs"][0]["fps"], 10.0)
        resample = [t for t in manifest["transformations"] if t["name"] == "resample_fps"][0]
        self.assertEqual(resample["params"]["dropped_or_repeated"], "dropped")

    def test_a_trim_keeps_only_the_requested_seconds(self) -> None:
        manifest = self.run_ingest(start_sec=1.0, end_sec=2.0)
        self.assertEqual(manifest["outputs"][0]["frames"], 30)
        trim = [t for t in manifest["transformations"] if t["name"] == "trim"][0]
        self.assertEqual(trim["params"]["start_sec"], 1.0)
        self.assertEqual(trim["params"]["end_sec"], 2.0)

    def test_an_end_past_the_file_is_clamped_and_recorded(self) -> None:
        manifest = self.run_ingest(end_sec=99.0)
        trim = [t for t in manifest["transformations"] if t["name"] == "trim"][0]
        self.assertTrue(trim["params"]["clamped_to_file_end"])
        self.assertAlmostEqual(trim["params"]["end_sec"], 3.0, places=2)
        self.assertTrue(any("clamped" in w for w in manifest["warnings"]))

    def test_splitting_writes_overlapping_clips(self) -> None:
        manifest = self.run_ingest(clip_seconds=1.0, overlap_seconds=0.5)
        self.assertEqual([o["frames"] for o in manifest["outputs"]], [30, 30, 30, 30, 30])
        self.assertEqual(manifest["outputs"][1]["source_start_sec"], 0.5)
        for output in manifest["outputs"]:
            self.assertTrue(Path(output["path"]).exists())

    def test_frames_mode_writes_one_image_per_output_frame(self) -> None:
        manifest = self.run_ingest(emit="frames", target_fps=10.0, frame_format="png")
        images = sorted(self.path_for("test_frames_mode_writes_one_image_per_output_frame").glob("frame_*.png"))
        self.assertEqual(len(images), 30)
        self.assertEqual(manifest["outputs"][0]["kind"], "frames")

    def test_the_manifest_records_every_transformation_with_parameters(self) -> None:
        manifest = self.run_ingest(size=(80, 60), target_fps=15.0, clip_seconds=1.0,
                                   roi=[(0.0, 0.0), (0.5, 0.0), (0.5, 0.5), (0.0, 0.5)])
        names = [t["name"] for t in manifest["transformations"]]
        self.assertEqual(names, ["trim", "roi_crop", "resize", "resample_fps", "split"])
        resize = manifest["transformations"][2]["params"]
        self.assertEqual(resize["from"], "80x60")
        self.assertEqual(resize["to"], "80x60")
        self.assertEqual(manifest["source"]["width"], self.WIDTH)
        self.assertEqual(manifest["source"]["fps"], float(self.FPS))
        self.assertIn("created_at", manifest)


class TestGeometry(IngestCase):
    def test_a_crop_keeps_the_region_it_was_given(self) -> None:
        """The top-left quadrant is red-ish in BGR; after cropping to it, so is every pixel."""
        manifest = self.run_ingest(roi=[(0.0, 0.0), (0.5, 0.0), (0.5, 0.5), (0.0, 0.5)], size=(40, 40))
        frames = self.read_frames(Path(manifest["outputs"][0]["path"]))
        expected_b, expected_g, expected_r = self.QUADRANTS["top_left"]
        centre = frames[0][20, 20].astype(float)
        # mp4v subsamples chroma and the resize blends the edges, so the exact
        # values drift; what has to survive is which colour the region is.
        self.assertGreater(centre[2], centre[0] + 80, "the crop should be the red quadrant")
        self.assertGreater(centre[2], centre[1] + 80)
        self.assertAlmostEqual(float(centre[2]), expected_r, delta=30)

    def test_the_crop_polygon_is_re_exported_in_output_coordinates(self) -> None:
        manifest = self.run_ingest(roi=[(0.25, 0.25), (0.75, 0.25), (0.75, 0.75), (0.25, 0.75)], size=(80, 60))
        crop = [t for t in manifest["transformations"] if t["name"] == "roi_crop"][0]["params"]
        self.assertEqual(crop["crop_box_px"], {"x": 40, "y": 30, "w": 80, "h": 60})
        for x, y in crop["polygon_in_output"]:
            self.assertTrue(0.0 <= x <= 1.0 and 0.0 <= y <= 1.0)

    def test_padding_keeps_the_content_centred(self) -> None:
        manifest = self.run_ingest(size=(80, 120))
        resize = [t for t in manifest["transformations"] if t["name"] == "resize"][0]["params"]
        self.assertEqual(resize["content"], "80x60")
        self.assertEqual(resize["pad_px"], {"x": 0, "y": 30})
        frames = self.read_frames(Path(manifest["outputs"][0]["path"]))
        top_row = frames[0][0].reshape(-1, 3).mean(axis=0)
        self.assertLess(float(top_row.max()), 5.0, "the bar should be black")


class TestRefusals(IngestCase):
    def plan(self, **kwargs) -> "video_ingest.IngestPlan":
        return video_ingest.plan_ingest(video_ingest.IngestOptions(
            source=kwargs.pop("source", self.clip), out_dir=self.root / "refused", **kwargs))

    def test_a_target_larger_than_the_source_is_refused(self) -> None:
        with self.assertRaises(video_ingest.IngestError) as caught:
            self.plan(size=(640, 480))
        self.assertEqual(caught.exception.reason, "target_larger_than_source")
        self.assertIn("--allow-upscale", str(caught.exception))

    def test_upscaling_is_allowed_when_asked_and_recorded(self) -> None:
        plan = self.plan(size=(320, 240), allow_upscale=True)
        self.assertTrue(any("upscale" in w for w in plan.warnings))
        self.assertTrue(plan.transformations[1]["params"]["upscaled"])

    def test_an_roi_outside_the_frame_is_refused(self) -> None:
        with self.assertRaises(video_ingest.IngestError) as caught:
            self.plan(roi=[(0.1, 0.1), (1.4, 0.1), (0.9, 0.9)])
        self.assertEqual(caught.exception.reason, "roi_outside_frame")

    def test_an_overlap_as_long_as_the_clip_is_refused(self) -> None:
        with self.assertRaises(video_ingest.IngestError) as caught:
            self.plan(clip_seconds=1.0, overlap_seconds=1.0)
        self.assertEqual(caught.exception.reason, "bad_overlap")

    def test_a_missing_file_is_refused(self) -> None:
        with self.assertRaises(video_ingest.IngestError) as caught:
            self.plan(source=self.root / "nope.mp4")
        self.assertEqual(caught.exception.reason, "missing_input")

    def test_a_file_opencv_cannot_decode_is_refused(self) -> None:
        broken = self.root / "broken.mp4"
        broken.write_bytes(b"not a video" * 1000)
        with self.assertRaises(video_ingest.IngestError) as caught:
            self.plan(source=broken)
        self.assertEqual(caught.exception.reason, "unreadable_video")
        self.assertIn("ffmpeg", str(caught.exception))

    def test_a_start_past_the_end_is_refused(self) -> None:
        with self.assertRaises(video_ingest.IngestError) as caught:
            self.plan(start_sec=99.0)
        self.assertEqual(caught.exception.reason, "empty_trim")


class TestCommandLine(unittest.TestCase):
    def test_help_prints_without_torch(self) -> None:
        """``--help`` has to work on a machine that has no GPU stack installed.

        Nothing in video_ingest imports torch, ultralytics or the checkpoint, so
        argparse can answer before any of that would be needed. run_demo.py has
        the same test for the same reason.
        """
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "video_ingest.py"), "--help"],
            capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--roi", result.stdout)
        self.assertIn("--clip-seconds", result.stdout)

    def test_a_refusal_exits_2_and_explains_itself(self) -> None:
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "video_ingest.py"), "--source", "/does/not/exist.mp4",
             "--out", "/tmp/never-written"],
            capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("no such file", result.stderr)
        self.assertIn("hint:", result.stderr)
        self.assertFalse(Path("/tmp/never-written").exists(), "a refusal must not create output")
