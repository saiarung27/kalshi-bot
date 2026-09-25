#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from kalshi_bot.config import settings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Track near misses that later graduate into accepted observe candidates.")
    parser.add_argument("--limit", type=int, default=500, help="Max recent rows to load from each feed")
    parser.add_argument("--top", type=int, default=8, help="Rows to show per section")
    parser.add_argument("--minutes", type=int, default=240, help="Rolling window in minutes")
    return parser


def load_rows(path: Path, limit: int) -> list[dict]:
    if not path.exists():
        return []
    rows: list[dict] = []
    try:
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    return rows[-limit:]


def parse_dt(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def filter_recent(rows: list[dict], minutes: int) -> list[dict]:
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    result: list[dict] = []
    for row in rows:
        ts = parse_dt(str(row.get("recorded_at") or ""))
        if ts is None or ts < cutoff:
            continue
        row = dict(row)
        row["_recorded_at_dt"] = ts
        result.append(row)
    return result


def collect_near_misses(rows: list[dict]) -> dict[str, dict]:
    by_ticker: dict[str, dict] = {}
    for row in rows:
        recorded_at = row.get("_recorded_at_dt")
        for miss in row.get("near_misses") or []:
            if not isinstance(miss, dict):
                continue
            ticker = str(miss.get("ticker") or "")
            if not ticker:
                continue
            existing = by_ticker.get(ticker)
            if existing is None or recorded_at < existing["first_seen"]:
                by_ticker[ticker] = {
                    "first_seen": recorded_at,
                    "last_seen": recorded_at,
                    "count": 1,
                    "sample": miss,
                }
            else:
                existing["last_seen"] = max(existing["last_seen"], recorded_at)
                existing["count"] += 1
    return by_ticker


def collect_accepted_candidates(rows: list[dict]) -> dict[str, dict]:
    accepted: dict[str, dict] = {}
    for row in rows:
        recorded_at = row.get("_recorded_at_dt")
        for bucket in ("top_tradeable_candidates", "top_quoted_blocked_candidates", "top_watchlist_candidates", "top_candidates"):
            for candidate in row.get(bucket) or []:
                if not isinstance(candidate, dict):
                    continue
                ticker = str(candidate.get("market_ticker") or "")
                if not ticker:
                    continue
                existing = accepted.get(ticker)
                if existing is None or recorded_at < existing["first_seen"]:
                    accepted[ticker] = {
                        "first_seen": recorded_at,
                        "sample": candidate,
                    }
    return accepted


def format_candidate(candidate: dict) -> str:
    return (
        f"{candidate.get('market_ticker') or candidate.get('ticker') or ''} "
        f"entry={float(candidate.get('entry_price', candidate.get('yes_ask', 0.0)) or 0.0):.3f} "
        f"edge={float(candidate.get('edge_bps', 0.0) or 0.0):+.0f}bps "
        f"conf={float(candidate.get('confidence', 0.0) or 0.0):.2f}"
    )


def graduation_rows(near_misses: dict[str, dict], accepted: dict[str, dict], top: int) -> list[str]:
    rows: list[tuple[float, str]] = []
    for ticker, miss in near_misses.items():
        hit = accepted.get(ticker)
        if not hit:
            continue
        delta = hit["first_seen"] - miss["first_seen"]
        minutes = max(0.0, delta.total_seconds() / 60.0)
        rows.append(
            (
                minutes,
                f"{ticker} near_miss_to_accept={minutes:.1f}m "
                f"miss_reason={miss['sample'].get('reason','unknown')} "
                f"miss_ask={float(miss['sample'].get('yes_ask', 0.0) or 0.0):.3f} "
                f"accepted={format_candidate(hit['sample'])}",
            )
        )
    rows.sort(key=lambda item: item[0])
    return [line for _, line in rows[: max(1, top)]]


def still_waiting_rows(near_misses: dict[str, dict], accepted: dict[str, dict], top: int) -> list[str]:
    pending: list[tuple[float, str]] = []
    now = datetime.now(timezone.utc)
    for ticker, miss in near_misses.items():
        if ticker in accepted:
            continue
        age_minutes = max(0.0, (now - miss["last_seen"]).total_seconds() / 60.0)
        pending.append(
            (
                float(miss["sample"].get("yes_ask", 99.0) or 99.0),
                f"{ticker} age={age_minutes:.1f}m appearances={miss['count']} "
                f"reason={miss['sample'].get('reason','unknown')} "
                f"ask={float(miss['sample'].get('yes_ask', 0.0) or 0.0):.3f} "
                f"spread={float(miss['sample'].get('spread', 0.0) or 0.0):.3f} "
                f"vol={float(miss['sample'].get('volume', 0.0) or 0.0):.0f}",
            )
        )
    pending.sort(key=lambda item: item[0])
    return [line for _, line in pending[: max(1, top)]]


def summary_lines(near_misses: dict[str, dict], accepted: dict[str, dict]) -> list[str]:
    graduated = sum(1 for ticker in near_misses if ticker in accepted)
    total = len(near_misses)
    rate = (100.0 * graduated / total) if total else 0.0
    return [
        f"near_miss_tickers={total}",
        f"graduated={graduated}",
        f"graduation_rate={rate:.1f}%",
    ]


def print_section(title: str, rows: list[str]) -> None:
    print(title)
    if not rows:
        print("  none")
        return
    for row in rows:
        print(f"  {row}")


def main() -> int:
    args = build_parser().parse_args()
    near_rows = filter_recent(load_rows(settings.observe_near_miss_log_file, args.limit), args.minutes)
    run_rows = filter_recent(load_rows(settings.observe_log_file, args.limit), args.minutes)
    if not near_rows:
        print(f"No observe near-miss data found in {settings.observe_near_miss_log_file}")
        return 1

    near_misses = collect_near_misses(near_rows)
    accepted = collect_accepted_candidates(run_rows)

    print("Observe near-miss graduations")
    print(f"Near-miss source: {settings.observe_near_miss_log_file}")
    print(f"Observe-run source: {settings.observe_log_file}")
    print(f"Window: last {args.minutes}m")
    print()
    print_section("Summary", summary_lines(near_misses, accepted))
    print()
    print_section("Graduated", graduation_rows(near_misses, accepted, args.top))
    print()
    print_section("Still waiting", still_waiting_rows(near_misses, accepted, args.top))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
