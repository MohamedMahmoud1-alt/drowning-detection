"""Serve site/ on localhost, with the two headers Vercel sets.

The in-browser detector needs nothing special to *work*, but onnxruntime-web
only gets more than one WASM thread when the page is cross-origin isolated,
which needs these two response headers:

    Cross-Origin-Opener-Policy: same-origin
    Cross-Origin-Embedder-Policy: require-corp

`site/vercel.json` sets them in production. `python -m http.server` does not, so
the detector falls back to a single thread there: it still runs, just slower.
This script is the local equivalent of vercel.json.

    python scripts/serve_site.py                  # http://127.0.0.1:8000/app.html
    python scripts/serve_site.py --port 8080
    python scripts/serve_site.py --no-isolation   # no COOP/COEP, single thread

Stop it with Ctrl+C.
"""
from __future__ import annotations

import argparse
import functools
import http.server
import socket
import sys
from pathlib import Path

SITE_DIR = Path(__file__).resolve().parent.parent / "site"

# .wasm must be application/wasm or the browser refuses the streaming compile;
# .mjs must be JavaScript or the module load fails.
EXTRA_TYPES = {
    ".wasm": "application/wasm",
    ".mjs": "text/javascript",
    ".onnx": "application/octet-stream",
    ".woff2": "font/woff2",
}


class Handler(http.server.SimpleHTTPRequestHandler):
    # HTTP/1.1 keeps the connection open: the page pulls ~30 files, one of them
    # a 21 MB wasm, and one connection per file makes that noticeably slower.
    protocol_version = "HTTP/1.1"
    isolated = True

    def guess_type(self, path):  # noqa: D102 - inherited signature
        suffix = Path(str(path)).suffix.lower()
        if suffix in EXTRA_TYPES:
            return EXTRA_TYPES[suffix]
        return super().guess_type(path)

    def end_headers(self):
        if self.isolated:
            self.send_header("Cross-Origin-Opener-Policy", "same-origin")
            self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, fmt, *args):
        # One line per request is noise while a 20 MB wasm file loads; keep 4xx/5xx.
        if str(args[1] if len(args) > 1 else "").startswith(("4", "5")):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))


def port_is_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
        except OSError:
            return False
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description="Serve site/ locally for the in-browser detector")
    ap.add_argument("--port", type=int, default=8000, help="port to listen on (default 8000)")
    ap.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1)")
    ap.add_argument("--no-isolation", action="store_true",
                    help="do not send COOP/COEP; the detector runs on one WASM thread")
    args = ap.parse_args()

    if not (SITE_DIR / "app.html").is_file():
        print(f"site/app.html not found under {SITE_DIR}; run this from the repository root.", file=sys.stderr)
        return 1
    if not port_is_free(args.host, args.port):
        print(f"port {args.port} is already in use. Try --port 8080, or stop what is using it:\n"
              f"  Windows:  netstat -ano | findstr :{args.port}   then   taskkill /PID <pid> /F\n"
              f"  macOS/Linux:  lsof -i :{args.port}", file=sys.stderr)
        return 1

    Handler.isolated = not args.no_isolation
    serve = functools.partial(Handler, directory=str(SITE_DIR))
    with http.server.ThreadingHTTPServer((args.host, args.port), serve) as httpd:
        print(f"Serving {SITE_DIR}")
        print(f"  open:  http://{args.host}:{args.port}/app.html")
        print(f"  site:  http://{args.host}:{args.port}/index.html")
        print(f"  cross-origin isolated: {'yes (multi-thread WASM)' if Handler.isolated else 'no (single thread)'}")
        print("Ctrl+C to stop.")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nstopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
