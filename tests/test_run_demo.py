"""The command-line surface of src/run_demo.py.

Only the argument parsing is covered here; running a stream needs weights, a
video and a GPU, and belongs to the pipeline's own tests.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

try:
    import run_demo
except ImportError as exc:                                    # pragma: no cover
    raise unittest.SkipTest(f"run_demo needs OpenCV: {exc}")


class TestParseRoi(unittest.TestCase):
    def test_the_documented_comma_form_parses(self) -> None:
        """``--roi`` help shows "x1,y1 x2,y2"; the parser only split on colons.

        Following the documented example raised
        ``ValueError: not enough values to unpack``, which argparse reports as an
        invalid value with no hint about what it wanted.
        """
        self.assertEqual(
            run_demo.parse_roi("0.1,0.2 0.9,0.2 0.9,0.9"),
            [(0.1, 0.2), (0.9, 0.2), (0.9, 0.9)],
        )

    def test_the_colon_form_still_parses(self) -> None:
        self.assertEqual(
            run_demo.parse_roi("0.1:0.2 0.9:0.2 0.9:0.9"),
            [(0.1, 0.2), (0.9, 0.2), (0.9, 0.9)],
        )

    def test_mixed_separators_parse(self) -> None:
        self.assertEqual(run_demo.parse_roi("0,0 1,0 1:1"), [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0)])

    def test_too_few_points_is_refused(self) -> None:
        with self.assertRaises(argparse.ArgumentTypeError):
            run_demo.parse_roi("0.1,0.2 0.9,0.2")

    def test_an_odd_number_of_coordinates_is_refused(self) -> None:
        with self.assertRaises(argparse.ArgumentTypeError):
            run_demo.parse_roi("0.1,0.2 0.9,0.2 0.9")

    def test_a_non_numeric_value_is_refused_clearly(self) -> None:
        with self.assertRaises(argparse.ArgumentTypeError):
            run_demo.parse_roi("0.1,0.2 0.9,0.2 0.9,right")


class TestHelpWithoutTheGpuStack(unittest.TestCase):
    def test_help_prints_without_importing_torch(self) -> None:
        """``--help`` must work on a machine that has not installed torch.

        The module used to import realtime_pipeline (and therefore torch and
        ultralytics) at import time, so ``python src/run_demo.py --help`` died on
        ModuleNotFoundError before argparse ran.
        """
        result = subprocess.run(
            [sys.executable, str(SRC / "run_demo.py"), "--help"],
            capture_output=True, text=True, timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--roi", result.stdout)


if __name__ == "__main__":
    unittest.main()
