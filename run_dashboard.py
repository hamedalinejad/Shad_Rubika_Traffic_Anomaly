# -*- coding: utf-8 -*-
"""Start the TrafficWatch web dashboard (stdlib server + built React dist).

Usage (project root):
  bin\\python\\python.exe run_dashboard.py
  bin\\python\\python.exe run_dashboard.py --host 0.0.0.0 --port 8765

Environment (optional):
  DASHBOARD_HOST   default 127.0.0.1  (use 0.0.0.0 to accept LAN/server clients)
  DASHBOARD_PORT   default 8765

Notes:
  - Another React app on a *different* port does NOT block this dashboard.
  - Same port already in use → OSError; pick another port with --port.
  - Requires web-dashboard/dist (run: cd web-dashboard && npm run build).
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

WEB = ROOT / "web-dashboard"
DIST = WEB / "dist"


def _port_in_use(host: str, port: int) -> bool:
    # For 0.0.0.0 / "" check against localhost bind conflict is approximate.
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "", "::") else host
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((probe_host, int(port))) == 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Start SHAD/RUBIKA web dashboard")
    parser.add_argument(
        "--host",
        default=os.environ.get("DASHBOARD_HOST", "127.0.0.1"),
        help="Bind address (127.0.0.1 = this machine only; 0.0.0.0 = all interfaces)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("DASHBOARD_PORT", "8765")),
        help="TCP port (default 8765)",
    )
    args = parser.parse_args()

    if not DIST.is_dir() or not (DIST / "index.html").is_file():
        print("ERROR: React build not found.")
        print(f"  Expected: {DIST / 'index.html'}")
        print("  Build once on a machine with Node, then copy dist/ to the server:")
        print("    cd web-dashboard")
        print("    npm run build")
        raise SystemExit(2)

    if _port_in_use(args.host, args.port):
        print(f"ERROR: Port {args.port} is already in use on this host.")
        print("  Another process (maybe a different React/dashboard) is listening.")
        print("  Options:")
        print(f"    1) Stop the other process, or")
        print(f"    2) Start this dashboard on another port, e.g.:")
        print(f"       python run_dashboard.py --host {args.host} --port {args.port + 1}")
        raise SystemExit(3)

    # Export for server.py
    os.environ["DASHBOARD_HOST"] = str(args.host)
    os.environ["DASHBOARD_PORT"] = str(args.port)

    # Prefer running the maintained server next to dist layout.
    server_py = WEB / "server.py"
    if not server_py.is_file():
        alt = DIST / "server.py"
        if alt.is_file():
            server_py = alt
        else:
            print(f"ERROR: server.py not found at {WEB / 'server.py'}")
            raise SystemExit(2)

    print("=" * 64)
    print("TrafficWatch dashboard launcher")
    print(f"  Project : {ROOT}")
    print(f"  Dist    : {DIST}")
    print(f"  Server  : {server_py}")
    print(f"  URL     : http://{args.host}:{args.port}/")
    if args.host == "127.0.0.1":
        print("  Note    : bound to localhost only. Use --host 0.0.0.0 for remote access.")
    print("=" * 64)

    # Execute server.py as __main__ with updated env.
    import runpy
    sys.argv = [str(server_py)]
    # Ensure server resolves PROJECT_ROOT correctly when loaded from web-dashboard/
    os.chdir(ROOT)
    runpy.run_path(str(server_py), run_name="__main__")


if __name__ == "__main__":
    main()
