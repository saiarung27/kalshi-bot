#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from kalshi_bot.config import settings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Summarize observe liquidity and outcome memory.")
    parser.add_argument("--top", type=int, default=5, help="Rows to show per section")
    return parser


def load_memory(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def parse_dt(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def age_text(value: str) -> str:
    ts = parse_dt(value)
    if ts is None:
        return "unknown"
    seconds = max(0, int((datetime.now(timezone.utc) - ts).total_seconds()))
    if seconds < 60:
        return f"{seconds}s ago"
    minutes, seconds = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {seconds}s ago"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m ago"


def outcome_score(entry: dict[str, Any]) -> float:
    preview_hits = float(entry.get("preview_hits", 0.0) or 0.0)
    submit_hits = float(entry.get("submit_hits", 0.0) or 0.0)
    blocked_hits = float(entry.get("blocked_hits", 0.0) or 0.0)
    samples = preview_hits + submit_hits + blocked_hits
    if samples <= 0:
        return 0.0
    weighted = (0.45 * preview_hits) + (1.0 * submit_hits) - (0.35 * blocked_hits)
    return max(0.0, min(1.0, weighted / samples))


def effective_score(entry: dict[str, Any]) -> float:
    avg_score = float(entry.get("avg_score", 0.0) or 0.0)
    tradeable_hits = float(entry.get("tradeable_hits", 0.0) or 0.0)
    samples = float(entry.get("samples", 0.0) or 0.0)
    hit_rate = tradeable_hits / samples if samples > 0 else 0.0
    return max(0.0, min(1.0, (0.50 * avg_score) + (0.25 * hit_rate) + (0.25 * outcome_score(entry))))


def entry_line(name: str, entry: dict[str, Any]) -> str:
    side_entries = entry.get("sides") or {}
    yes_score = effective_score(side_entries.get("yes") or {}) if side_entries else 0.0
    no_score = effective_score(side_entries.get("no") or {}) if side_entries else 0.0
    return (
        f"{name} score={effective_score(entry):.3f} "
        f"yes={yes_score:.3f} no={no_score:.3f} "
        f"liq={float(entry.get('avg_score', 0.0) or 0.0):.3f} "
        f"tradeable_hits={int(entry.get('tradeable_hits', 0) or 0)} "
        f"previews={int(entry.get('preview_hits', 0) or 0)} "
        f"submits={int(entry.get('submit_hits', 0) or 0)} "
        f"fills={int(entry.get('filled_hits', 0) or 0)} "
        f"wins={int(entry.get('profitable_hits', 0) or 0)} "
        f"losses={int(entry.get('loss_hits', 0) or 0)} "
        f"blocked={int(entry.get('blocked_hits', 0) or 0)} "
        f"last_outcome={float(entry.get('last_outcome_value', 0.0) or 0.0):+.2f} "
        f"updated={age_text(str(entry.get('updated_at') or ''))}"
    )


def print_section(title: str, rows: list[str]) -> None:
    print(title)
    if not rows:
        print("  none")
        return
    for row in rows:
        print(f"  {row}")


def top_entries(bucket: dict[str, dict[str, Any]], limit: int) -> list[str]:
    ranked = sorted(bucket.items(), key=lambda item: (effective_score(item[1]), float(item[1].get("avg_score", 0.0) or 0.0)), reverse=True)
    return [entry_line(name, entry) for name, entry in ranked[:limit]]


def blocked_entries(bucket: dict[str, dict[str, Any]], limit: int) -> list[str]:
    ranked = sorted(
        bucket.items(),
        key=lambda item: (
            int(item[1].get("blocked_hits", 0) or 0),
            -effective_score(item[1]),
        ),
        reverse=True,
    )
    filtered = [(name, entry) for name, entry in ranked if int(entry.get("blocked_hits", 0) or 0) > 0]
    return [entry_line(name, entry) for name, entry in filtered[:limit]]


def recent_entries(bucket: dict[str, dict[str, Any]], limit: int) -> list[str]:
    ranked = sorted(
        bucket.items(),
        key=lambda item: parse_dt(str(item[1].get("updated_at") or "")) or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    return [entry_line(name, entry) for name, entry in ranked[:limit]]


def directional_entries(bucket: dict[str, dict[str, Any]], *, positive: bool, limit: int) -> list[str]:
    ranked = sorted(
        bucket.items(),
        key=lambda item: float(item[1].get("last_outcome_value", 0.0) or 0.0),
        reverse=positive,
    )
    rows: list[str] = []
    for name, entry in ranked:
        value = float(entry.get("last_outcome_value", 0.0) or 0.0)
        if positive and value <= 0:
            continue
        if not positive and value >= 0:
            continue
        rows.append(entry_line(name, entry))
        if len(rows) >= limit:
            break
    return rows


def main() -> int:
    args = build_parser().parse_args()
    payload = load_memory(settings.observe_liquidity_memory_file)
    if not payload:
        print(f"No observe memory data found in {settings.observe_liquidity_memory_file}")
        return 1

    events = payload.get("events", {}) or {}
    markets = payload.get("markets", {}) or {}
    print("Observe memory summary")
    print(f"Source: {settings.observe_liquidity_memory_file}")
    print(f"Updated: {payload.get('updated_at') or 'unknown'}")
    print(f"Events tracked: {len(events)}")
    print(f"Markets tracked: {len(markets)}")
    print()
    print_section("Top event families", top_entries(events, args.top))
    print()
    print_section("Most blocked event families", blocked_entries(events, args.top))
    print()
    print_section("Recent market memory", recent_entries(markets, args.top))
    print()
    print_section("Improving by last outcome", directional_entries(events, positive=True, limit=args.top))
    print()
    print_section("Degrading by last outcome", directional_entries(events, positive=False, limit=args.top))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
