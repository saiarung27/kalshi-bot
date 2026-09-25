#!/usr/bin/env python3
from __future__ import annotations

import json
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from repo_bootstrap import bootstrap_repo_python

bootstrap_repo_python(Path(__file__).resolve().parents[1])

from kalshi_bot.config import settings
from kalshi_bot.utils.persistence import append_jsonl, load_json_file


ROOT = Path(__file__).resolve().parents[1]
OUT_PATH = ROOT / "data" / "paper_24h_monitor.jsonl"
POLL_SECONDS = 300
RUN_SECONDS = 24 * 60 * 60


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().isoformat()


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _parse_dt(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _age_seconds(value: Any) -> float | None:
    parsed = _parse_dt(value)
    if parsed is None:
        return None
    return max(0.0, (utc_now() - parsed).total_seconds())


def _tail_jsonl(path: Path, limit: int) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
    except OSError:
        return []
    for line in lines:
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def _launchd_services() -> dict[str, dict[str, Any]]:
    proc = subprocess.run(["launchctl", "list"], capture_output=True, text=True, check=False)
    services: dict[str, dict[str, Any]] = {}
    for line in proc.stdout.splitlines():
        if "kalshi-research-bot" not in line or "poly" in line.lower():
            continue
        parts = line.split()
        if len(parts) < 3:
            continue
        services[parts[2]] = {
            "pid": parts[0],
            "status": parts[1],
        }
    return services


def _tail_text(path: Path, limit: int) -> list[str]:
    if not path.exists():
        return []
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
    except OSError:
        return []


def snapshot() -> dict[str, Any]:
    services = _launchd_services()
    paper_rows = _tail_jsonl(settings.paper_telemetry_file, 5)
    paper = paper_rows[-1] if paper_rows else {}
    risk = load_json_file(str(settings.live_risk_state_file), default={}) or {}
    paper_age = _age_seconds(paper.get("recorded_at"))
    paper_err_tail = _tail_text(ROOT / "logs" / "paper.err", 20)
    live_auto_running = "com.local.kalshi-research-bot.live-auto" in services
    blockers: list[str] = []
    if "com.local.kalshi-research-bot.observe" not in services:
        blockers.append("observe_service_missing")
    if "com.local.kalshi-research-bot.paper" not in services:
        blockers.append("paper_service_missing")
    if "com.local.kalshi-research-bot.dashboard" not in services:
        blockers.append("dashboard_service_missing")
    if live_auto_running:
        blockers.append("live_auto_running")
    if settings.live_order_submit_enabled:
        blockers.append("live_order_submit_enabled")
    if settings.live_autonomous_submit_enabled:
        blockers.append("live_autonomous_submit_enabled")
    if not bool(risk.get("kill_switch_enabled")):
        blockers.append("kill_switch_off")
    if paper_age is None or paper_age > 10 * 60:
        blockers.append("paper_telemetry_stale")
    if int(paper.get("opened_count") or 0) > 0:
        blockers.append("paper_opened_trade")

    return {
        "recorded_at": utc_now_iso(),
        "ok": not blockers,
        "blockers": blockers,
        "services": services,
        "paper": {
            "recorded_at": paper.get("recorded_at"),
            "age_seconds": round(paper_age, 1) if paper_age is not None else None,
            "cycle": paper.get("cycle"),
            "candidates": paper.get("candidate_count"),
            "opened_last_cycle": paper.get("opened_count"),
            "closed_last_cycle": paper.get("closed_count"),
            "cash": _safe_float(paper.get("cash")),
            "equity": _safe_float(paper.get("equity")),
            "open_positions": paper.get("open_positions"),
            "skip_reasons": paper.get("entry_skip_reason_counts") or {},
        },
        "safety": {
            "kill_switch_enabled": bool(risk.get("kill_switch_enabled")),
            "kill_switch_reason": str(risk.get("kill_switch_reason") or ""),
            "live_order_submit_enabled": settings.live_order_submit_enabled,
            "live_autonomous_submit_enabled": settings.live_autonomous_submit_enabled,
            "live_auto_running": live_auto_running,
        },
        "paper_err_tail": paper_err_tail[-5:],
    }


def main() -> int:
    started = time.monotonic()
    tick = 0
    print(f"[paper-24h-monitor] start utc={utc_now_iso()} poll_seconds={POLL_SECONDS}", flush=True)
    while (time.monotonic() - started) < RUN_SECONDS:
        tick += 1
        row = snapshot()
        row["tick"] = tick
        append_jsonl(str(OUT_PATH), row)
        paper = row["paper"]
        print(
            "[paper-24h-monitor] "
            f"tick={tick} ok={row['ok']} blockers={','.join(row['blockers']) or 'none'} "
            f"cycle={paper.get('cycle')} candidates={paper.get('candidates')} "
            f"opened={paper.get('opened_last_cycle')} equity=${_safe_float(paper.get('equity')):.2f} "
            f"paper_age={paper.get('age_seconds')}",
            flush=True,
        )
        time.sleep(POLL_SECONDS)
    print(f"[paper-24h-monitor] complete utc={utc_now_iso()} ticks={tick}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
