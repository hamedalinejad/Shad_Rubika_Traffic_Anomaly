"""TrafficWatch V4 dashboard. Only fixed, read-only resources are served."""
from __future__ import annotations

import argparse
import base64
import gzip
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import threading
import traceback
from urllib.parse import parse_qs, urlsplit
import webbrowser

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from collector_v4.collector import load_registry
from collector_v4.grid import GRID_MS, DAY_MS, due_slot, mature_slot, floor_slot
from src.builder import Pipeline, VERSION, now_ms, settings, window

ASSETS = {"/": ("index.html", "text/html"), "/index.html": ("index.html", "text/html"),
          "/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css")}


def rebuild(pipelines, stop):
    while not stop.is_set():
        now = now_ms()
        for pipe in pipelines:
            if stop.is_set():
                return
            try:
                pipe.refresh(now=now)
            except Exception:
                if pipe.state != "error":
                    traceback.print_exc()
                pipe.state = "error"
        stop.wait(5)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body, mime="application/json", code=200, auth=False):
        compress = len(body) > 1800 and "gzip" in self.headers.get("Accept-Encoding", "")
        if compress:
            body = gzip.compress(body, compresslevel=2)
        self.send_response(code)
        if compress:
            self.send_header("Content-Encoding", "gzip")
        if auth:
            self.send_header("WWW-Authenticate", 'Basic realm="TrafficWatch"')
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        try:
            self.route()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except (ValueError, KeyError, OverflowError):
            self.reply(b'{"error":"Invalid parameters"}', code=400)
        except Exception:
            traceback.print_exc()
            self.reply(b'{"error":"Dashboard error"}', code=500)

    def route(self):
        if self.server.auth and not hmac.compare_digest(
                self.headers.get("Authorization", "").encode(), self.server.auth):
            return self.reply(b'{"error":"Authentication required"}', code=401, auth=True)
        url = urlsplit(self.path)
        if url.path in ASSETS:
            name, mime = ASSETS[url.path]
            return self.reply((ROOT / "web" / name).read_bytes(), mime)
        if url.path not in {"/api/monitor", "/api/status"}:
            return self.reply(b'{"error":"Not found"}', code=404)
        now = now_ms()
        due = due_slot(now)
        params = parse_qs(url.query, max_num_fields=8)
        end = int(params.get("end", ["0"])[0])
        live = end == 0
        end = due if live else min(due, floor_slot(end))
        slots = int(params.get("slots", ["360"])[0])
        if not 15 <= slots <= 7 * DAY_MS // GRID_MS:
            raise ValueError("Range")
        start = end - (slots - 1) * GRID_MS
        if end < 0:
            raise ValueError("Time")
        cfg = settings()
        response = dict(now=now, due=due, mature=mature_slot(now), start=start, end=end,
                        live=live, version=VERSION, graphs=[], cfg=cfg)
        for pipe in self.server.pipelines:
            graph = pipe.summary()
            if url.path == "/api/monitor":
                result = window(pipe.current, start, end, live, mature_slot(now))
                if result:
                    graph.update(result)
            response["graphs"].append(graph)
        self.reply(json.dumps(response, allow_nan=False, separators=(",", ":")).encode())


def main():
    parser = argparse.ArgumentParser(description="TrafficWatch for Shad/Rubika")
    parser.add_argument("--host", default=os.getenv("DASHBOARD_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("DASHBOARD_PORT", "8765")))
    parser.add_argument("positional", nargs="?", type=int)
    parser.add_argument("--open", action="store_true")
    parser.add_argument("--auto-port", action="store_true")
    args = parser.parse_args()
    token = os.getenv("DASHBOARD_API_TOKEN")
    if args.host not in {"127.0.0.1", "localhost"} and not token:
        parser.error("Remote binding needs DASHBOARD_API_TOKEN. Use a TLS reverse proxy.")
    port = args.positional or args.port
    for offset in range(30 if args.auto_port else 1):
        try:
            server = ThreadingHTTPServer((args.host, port + offset), Handler)
            break
        except OSError:
            if not args.auto_port or offset == 29:
                raise
    server.auth = b"Basic " + base64.b64encode(("monitor:" + token).encode()) if token else None
    server.pipelines = [Pipeline(g) for g in load_registry()["graphs"]]
    stop = threading.Event()
    worker = threading.Thread(target=rebuild, args=(server.pipelines, stop), daemon=True)
    worker.start()
    address = f"http://{args.host}:{server.server_port}/"
    print("TrafficWatch", VERSION, address, flush=True)
    if args.open:
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.server_close()
        worker.join(timeout=5)


if __name__ == "__main__":
    main()
