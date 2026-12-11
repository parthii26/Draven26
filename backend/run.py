"""Convenience launcher.

    python run.py

Equivalent to:
    uvicorn app.main:app --reload --host 127.0.0.1 --port 8000

Binds to 127.0.0.1 by default: this M1 build has no authentication and must not
be reachable from other machines.
"""

from __future__ import annotations

import argparse

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Draven backend.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true", help="Auto-reload on change")
    args = parser.parse_args()

    uvicorn.run(
        "app.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level="info",
    )


if __name__ == "__main__":
    main()
