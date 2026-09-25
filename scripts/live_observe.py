#!/usr/bin/env python3
from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from repo_bootstrap import bootstrap_repo_python

bootstrap_repo_python(Path(__file__).resolve().parents[1])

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


def summarize_preflight(report: dict) -> list[str]:
    checks = report.get("checks") or {}
    summary: list[str] = []
    risk = checks.get("risk") or {}
    risk_checks = risk.get("checks") or {}
    risk_summary = risk.get("summary") or {}
    summary.append(
        "[live-observe] readiness "
        f"ready_for_live_trading={bool(report.get('ready_for_live_trading'))} "
        f"env={report.get('env', settings.kalshi_env)}"
    )
    summary.append(
        "[live-observe] risk "
        f"ok={bool(risk.get('ok'))} "
        f"open_positions={int(risk_summary.get('open_positions') or 0)} "
        f"orders_last_hour={int(risk_summary.get('orders_last_hour') or 0)} "
        f"open_orders={int(risk_summary.get('open_like_orders') or 0)} "
        f"daily_loss=${float(risk_summary.get('daily_loss_dollars', 0.0) or 0.0):.2f} "
        f"reconcile_mismatches={int(risk_summary.get('reconcile_mismatch_count') or 0)}"
    )
    summary.append(
        "[live-observe] reconcile "
        f"ok={bool(risk_checks.get('reconcile', {}).get('ok'))} "
        f"reasons={','.join(risk_checks.get('reconcile', {}).get('mismatch_reasons') or []) or 'none'}"
    )
    summary.append(
        "[live-observe] kill_switch "
        f"enabled={bool(risk_checks.get('kill_switch', {}).get('enabled'))} "
        f"reason={risk_checks.get('kill_switch', {}).get('reason') or 'none'}"
    )
    return summary


def main() -> int:
    print("[live-observe] mode=observe-only orders_disabled=true")
    report = run_preflight()
    print(json.dumps(report, indent=2))
    for line in summarize_preflight(report):
        print(line)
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
