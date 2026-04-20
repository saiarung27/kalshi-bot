#!/usr/bin/env python3
from __future__ import annotations

import json
import time
from pathlib import Path

from kalshi_bot.config import settings


def newest_log_file() -> Path | None:
    log_path = settings.runtime_log_file
    if log_path.is_file():
        return log_path
    log_dir = log_path.parent
    if not log_dir.exists():
        return None
    candidates = sorted(
        [path for path in log_dir.glob("kalshi_bot.log*") if path.is_file()],
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    return candidates[0] if candidates else None


def tail_lines(path: Path, limit: int = 200) -> list[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
    except Exception:
        return []


def parse_log_health(lines: list[str]) -> dict:
    joined = "\n".join(lines)
    stream_enabled = "Paper stream enabled" in joined
    fallback_count = sum("falling back to polling mode" in line for line in lines)
    ws_events = sum("WS " in line for line in lines)
    cycle_lines = [line for line in lines if "Paper cycle=" in line]
    latest_cycle = cycle_lines[-1] if cycle_lines else ""
    error_count = sum("ERROR" in line for line in lines)
    return {
        "stream_enabled_recently": stream_enabled,
        "fallback_count": fallback_count,
        "ws_event_lines": ws_events,
        "error_count": error_count,
        "latest_cycle_line": latest_cycle,
    }


def parse_telemetry() -> dict:
    telemetry_path = settings.paper_telemetry_file
    if not telemetry_path.exists():
        return {"exists": False, "records": 0, "last_record_age_seconds": None}
    lines = tail_lines(telemetry_path, limit=200)
    rows = []
    for line in lines:
        try:
            rows.append(json.loads(line))
        except Exception:
            continue
    if not rows:
        return {"exists": True, "records": 0, "last_record_age_seconds": None}
    last = rows[-1]
    recorded_at = last.get("recorded_at") or ""
    age = None
    if recorded_at:
        try:
            ts = time.mktime(time.strptime(recorded_at[:19], "%Y-%m-%dT%H:%M:%S"))
            age = round(max(0.0, time.time() - ts), 1)
        except Exception:
            age = None
    return {
        "exists": True,
        "records": len(rows),
        "last_record_age_seconds": age,
        "latest_cycle": last.get("cycle"),
        "latest_equity": last.get("equity"),
        "latest_open_positions": last.get("open_positions"),
        "latest_stream_mode": last.get("stream_mode"),
    }


def main() -> int:
    log_file = newest_log_file()
    if not log_file:
        print(json.dumps({"ok": False, "error": "no log file found"}))
        return 1
    log_age_seconds = round(max(0.0, time.time() - log_file.stat().st_mtime), 1)
    lines = tail_lines(log_file, limit=250)
    log_health = parse_log_health(lines)
    telemetry = parse_telemetry()
    ok = (
        log_age_seconds <= 300
        and log_health["error_count"] <= 5
        and telemetry.get("exists", False)
    )
    print(
        json.dumps(
            {
                "ok": ok,
                "log_file": str(log_file),
                "log_age_seconds": log_age_seconds,
                "log_health": log_health,
                "telemetry": telemetry,
            },
            indent=2,
        )
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
