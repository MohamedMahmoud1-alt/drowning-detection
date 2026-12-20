"""Check this machine and start what can be started, for the local run.

    python scripts/start_local.py                # checks, then serves the site
    python scripts/start_local.py --pipeline     # also runs the detector on the
                                                 # demo clip that ships in the repo
    python scripts/start_local.py --no-serve     # checks (and --pipeline) only
    python scripts/start_local.py --port 8080

Run it with the interpreter from the virtual environment, from the repository
root, so the checks describe the environment the pipeline will actually use:

    Windows:      .\\.venv\\Scripts\\python.exe scripts\\start_local.py
    macOS/Linux:  .venv/bin/python scripts/start_local.py

It installs nothing, downloads nothing, writes only under outputs/, and never
starts Docker or n8n. Ctrl+C stops the web server.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
WEIGHTS = ROOT / "weights" / "best.pt"
SITE_MODEL = SITE / "assets" / "model" / "best.onnx"
DEMO_CLIP = SITE / "assets" / "demo_clip.mp4"
REQUIRED_MODULES = [("torch", "torch"), ("torchvision", "torchvision"),
                    ("ultralytics", "ultralytics"), ("cv2", "opencv-python"),
                    ("numpy", "numpy"), ("yaml", "pyyaml"), ("lap", "lapx")]

OK, WARN, BAD = "  ok  ", " warn ", "  !!  "


def say(tag: str, text: str) -> None:
    print(f"[{tag}] {text}")


def check_python() -> bool:
    v = sys.version_info
    say(OK if v >= (3, 9) else BAD, f"python {v.major}.{v.minor}.{v.micro}  ({sys.executable})")
    if v < (3, 9):
        say(BAD, "this project needs Python 3.9 or newer; 3.10-3.12 is the safe range")
        return False
    return True


def check_modules() -> bool:
    missing = []
    for module, package in REQUIRED_MODULES:
        if importlib.util.find_spec(module) is None:
            missing.append(package)
    if not missing:
        say(OK, "dependencies: torch, torchvision, ultralytics, opencv, numpy, pyyaml, lapx")
        return True
    say(BAD, "missing: " + ", ".join(missing))
    say(BAD, "install them into this interpreter with:")
    print("          " + Path(sys.executable).name + " -m pip install -r requirements.txt")
    print("          (torch and torchvision first, from the CPU index, if pip picks a huge build:")
    print("           pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu)")
    return False


def check_files() -> bool:
    ok = True
    for path, what in ((WEIGHTS, "detector checkpoint (ships with the repo)"),
                       (SITE_MODEL, "in-browser model (ships with the repo)"),
                       (SITE / "app.html", "the site")):
        if path.is_file():
            say(OK, f"{path.relative_to(ROOT)}  {path.stat().st_size:,} bytes  - {what}")
        else:
            say(BAD, f"{path.relative_to(ROOT)} is missing - {what}")
            ok = False
    if not ok:
        say(BAD, "a fresh clone has these files; if one is missing, re-clone the repository")
    return ok


def check_docker() -> None:
    if shutil.which("docker") is None:
        say(WARN, "docker not found: the n8n chain (part 3 of the guide) needs Docker Desktop")
        return
    try:
        proc = subprocess.run(["docker", "info"], capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        say(WARN, "docker is installed but did not answer: start Docker Desktop and try again")
        return
    if proc.returncode == 0:
        say(OK, "docker is running (the n8n chain can start)")
    else:
        say(WARN, "docker is installed but not running: start Docker Desktop before part 3")


def run_pipeline(seconds: int) -> bool:
    if not WEIGHTS.is_file() or not DEMO_CLIP.is_file():
        say(BAD, "cannot run the pipeline without weights/best.pt and site/assets/demo_clip.mp4")
        return False
    out = ROOT / "outputs" / "local_check.mp4"
    report = ROOT / "outputs" / "local_check.json"
    cmd = [sys.executable, str(ROOT / "src" / "run_demo.py"),
           "--weights", str(WEIGHTS), "--source", str(DEMO_CLIP),
           "--output", str(out), "--report", str(report)]
    if seconds:
        cmd += ["--max-frames", str(seconds * 30)]
    print("\n$ " + " ".join(cmd) + "\n")
    proc = subprocess.run(cmd, cwd=str(ROOT))
    if proc.returncode != 0:
        say(BAD, "the pipeline exited with an error (see the lines above)")
        return False
    say(OK, f"pipeline finished: {out.relative_to(ROOT)} and {report.relative_to(ROOT)}")
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description="Check this machine, then serve the site locally")
    ap.add_argument("--port", type=int, default=8000, help="site port (default 8000, next free one if taken)")
    ap.add_argument("--no-serve", action="store_true", help="checks only, do not start the web server")
    ap.add_argument("--no-isolation", action="store_true", help="serve without COOP/COEP (single-thread WASM)")
    ap.add_argument("--pipeline", action="store_true", help="run the detector on site/assets/demo_clip.mp4 first")
    ap.add_argument("--pipeline-seconds", type=int, default=0,
                    help="with --pipeline, stop after N seconds of video (0 = the whole 10 s clip)")
    args = ap.parse_args()

    try:  # keep the checks visible when the output is piped or redirected
        sys.stdout.reconfigure(line_buffering=True)
    except AttributeError:  # pragma: no cover - older interpreters
        pass

    print(f"\nRepository: {ROOT}\n")
    py_ok = check_python()
    deps_ok = check_modules()
    files_ok = check_files()
    check_docker()

    if args.pipeline:
        print()
        if py_ok and deps_ok:
            run_pipeline(args.pipeline_seconds)
        else:
            say(BAD, "skipping the pipeline run: fix the two lines above first")

    if args.no_serve:
        print("\nDone. Nothing was started.\n")
        return 0 if (py_ok and deps_ok and files_ok) else 1

    print()
    from serve_site import Handler, port_is_free  # same directory as this file

    port = args.port
    while port < args.port + 20 and not port_is_free("127.0.0.1", port):
        say(WARN, f"port {port} is taken, trying {port + 1}")
        port += 1
    Handler.isolated = not args.no_isolation
    import functools
    import http.server

    serve = functools.partial(Handler, directory=str(SITE))
    with http.server.ThreadingHTTPServer(("127.0.0.1", port), serve) as httpd:
        print(f"Serving site/ on http://127.0.0.1:{port}")
        print(f"  detector page:  http://127.0.0.1:{port}/app.html")
        print(f"  project page:   http://127.0.0.1:{port}/index.html")
        print("  stop with Ctrl+C\n")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nstopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
