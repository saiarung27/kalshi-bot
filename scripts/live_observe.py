#!/usr/bin/env python3
from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path

from kalshi_bot.config import settings
from kalshi_bot.engine import KalshiResearchEngine
from kalshi_bot.user_stream import UserStreamMonitor


ROOT = Path(__file__).resolve().parents[1]


def run_preflight() -> dict:
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "live_readiness_check.py")],
        capture_output=True,
        text=True,
    )
    output = (proc.stdout or proc.stderr or "").strip()
    try:
        return json.loads(output)
    except Exception:
        return {"ok": False, "parse_error": output, "ready_for_live_trading": False}


def start_user_stream_background() -> threading.Thread:
    monitor = UserStreamMonitor()
    thread = threading.Thread(
        target=monitor.consume,
        kwargs={"market_tickers": None, "include_fills": True},
        name="kalshi-user-stream",
        daemon=True,
    )
    thread.start()
    return thread


def main() -> int:
    print("[live-observe] mode=observe-only orders_disabled=true")
    report = run_preflight()
    print(json.dumps(report, indent=2))
    if not report.get("ready_for_live_trading"):
        print("[live-observe] preflight failed; not starting observe loop")
        return 1

    if settings.live_observe_enable_user_stream:
        print("[live-observe] starting authenticated user stream monitor")
        start_user_stream_background()
    else:
        print("[live-observe] user stream monitor disabled by config")

    engine = KalshiResearchEngine()
    try:
        engine.observe_stream()
        return 0
    finally:
        engine.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
