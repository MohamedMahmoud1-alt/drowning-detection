#!/usr/bin/env python3
"""Keep the figures on the project page identical to the ones in results/.

``site/`` is deployed as its own directory, so ``site/index.html`` cannot point at
``../results/figures/...``: the same PNG has to exist twice. Copying it by hand is
how the two drift apart, and a page that shows an older confusion matrix than the
repository is worse than a page with no figure. This script owns that copy.

    python scripts/sync_site_assets.py --check   # exit 1 if site/assets is out of date
    python scripts/sync_site_assets.py --write   # copy, then verify byte identity

``--check`` is the default. ``tests/test_repo_consistency.py`` runs the same check, so
a stale copy fails the test suite instead of reaching the deployed page.

Frames (``frame_0*.jpg``) and the demo clip are produced by ``src/run_demo.py`` from a
source video that is not in the repository; they are committed once and not synced.
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

#: figure in results/figures/ -> the name site/index.html loads from site/assets/
SHARED_FIGURES = {
    "confusion_matrix.png": "confusion_matrix.png",
    "BoxPR_curve.png": "BoxPR_curve.png",
    "realtime_benchmark_test_pool.png": "realtime_benchmark_test_pool.png",
}


def sha256(path: Path) -> str:
    """Hex digest of a file, so the comparison is byte-exact rather than size-based."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def out_of_date(root: Path = REPO_ROOT) -> list:
    """Return ``(source, target, reason)`` for every shared figure that is not in sync."""
    problems = []
    for source_name, target_name in SHARED_FIGURES.items():
        source = root / "results" / "figures" / source_name
        target = root / "site" / "assets" / target_name
        if not source.exists():
            problems.append((source, target, "missing from results/figures"))
        elif not target.exists():
            problems.append((source, target, "missing from site/assets"))
        elif sha256(source) != sha256(target):
            problems.append((source, target, "differs from results/figures"))
    return problems


def main(argv=None) -> int:
    """Check (default) or write the copies, then report what was found."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--write", action="store_true", help="copy the figures into site/assets/")
    ap.add_argument("--check", action="store_true", help="only report (the default)")
    args = ap.parse_args(argv)

    if args.write:
        for source_name, target_name in SHARED_FIGURES.items():
            source = REPO_ROOT / "results" / "figures" / source_name
            target = REPO_ROOT / "site" / "assets" / target_name
            if not source.exists():
                print(f"missing source figure: {source}", file=sys.stderr)
                return 2
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            print(f"copied {source_name} -> site/assets/{target_name}")

    problems = out_of_date()
    if problems:
        for source, target, reason in problems:
            print(f"{target.relative_to(REPO_ROOT)}: {reason} ({source.relative_to(REPO_ROOT)})", file=sys.stderr)
        print("run: python scripts/sync_site_assets.py --write", file=sys.stderr)
        return 1

    print(f"site/assets is in sync with results/figures ({len(SHARED_FIGURES)} figures)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
