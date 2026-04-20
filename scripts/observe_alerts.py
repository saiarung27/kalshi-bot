#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from kalshi_bot.config import settings


def load_alert_rows(path: Path, limit: int) -> list[dict]:
    if not path.exists():
        return []
    rows: list[dict] = []
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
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


def parse_recorded_at(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def format_candidate(candidate: dict | None) -> str:
    if not candidate:
        return "none"
    return (
        f"{candidate.get('market_ticker', '')} "
        f"side={str(candidate.get('trade_side', 'yes')).upper()} "
        f"edge={candidate.get('edge_bps', 0):+.0f}bps "
        f"conf={candidate.get('confidence', 0):.2f} "
        f"entry={candidate.get('entry_price', 0):.3f}"
    )


def format_age(ts: datetime | None) -> str:
    if ts is None:
        return "unknown"
    seconds = max(0, int((datetime.now(timezone.utc) - ts).total_seconds()))
    if seconds < 60:
        return f"{seconds}s ago"
    minutes, rem = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {rem}s ago"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m ago"


def latest_alerts(rows: list[dict], limit: int) -> list[str]:
    lines: list[str] = []
    for row in reversed(rows[-limit:]):
        candidate = row.get("candidate") or {}
        reasons = ",".join(row.get("reasons", []))
        recorded_at = parse_recorded_at(str(row.get("recorded_at") or ""))
        lines.append(
            f"{format_candidate(candidate)} reasons={reasons} "
            f"trend={float(row.get('trend_score', 0.0)):.1f} seen={format_age(recorded_at)}"
        )
    return lines


def frequent_tickers(rows: list[dict], limit: int) -> list[str]:
    counter: Counter[str] = Counter()
    latest: dict[str, dict] = {}
    for row in rows:
        candidate = row.get("candidate") or {}
        ticker = str(row.get("ticker") or candidate.get("market_ticker") or "")
        if not ticker:
            continue
        counter[ticker] += 1
        latest[ticker] = candidate
    return [
        f"{format_candidate(latest.get(ticker))} alerts={count}"
        for ticker, count in counter.most_common(limit)
    ]


def reason_counts(rows: list[dict], limit: int) -> list[str]:
    counter: Counter[str] = Counter()
    for row in rows:
        for reason in row.get("reasons", []):
            counter[str(reason)] += 1
    return [f"{reason} count={count}" for reason, count in counter.most_common(limit)]


def ticker_timelines(rows: list[dict], limit: int) -> list[str]:
    stats: dict[str, dict] = {}
    for row in rows:
        candidate = row.get("candidate") or {}
        ticker = str(row.get("ticker") or candidate.get("market_ticker") or "")
        if not ticker:
            continue
        recorded_at = parse_recorded_at(str(row.get("recorded_at") or ""))
        entry = stats.setdefault(
            ticker,
            {
                "first": recorded_at,
                "last": recorded_at,
                "count": 0,
                "candidate": candidate,
            },
        )
        if recorded_at is not None:
            if entry["first"] is None or recorded_at < entry["first"]:
                entry["first"] = recorded_at
            if entry["last"] is None or recorded_at > entry["last"]:
                entry["last"] = recorded_at
        entry["count"] += 1
        entry["candidate"] = candidate

    ranked = sorted(
        stats.items(),
        key=lambda item: (item[1]["count"], item[1]["last"] or datetime.min.replace(tzinfo=timezone.utc)),
        reverse=True,
    )
    lines: list[str] = []
    for ticker, entry in ranked[:limit]:
        first = entry["first"]
        last = entry["last"]
        span = "unknown"
        if first is not None and last is not None:
            span_seconds = max(0, int((last - first).total_seconds()))
            span = f"{span_seconds}s"
        lines.append(
            f"{format_candidate(entry['candidate'])} alerts={entry['count']} "
            f"first={format_age(first)} latest={format_age(last)} span={span}"
        )
    return lines


def print_section(title: str, lines: list[str]) -> None:
    print(title)
    if lines:
        for line in lines:
            print(f"  {line}")
    else:
        print("  none")


def main() -> int:
    parser = argparse.ArgumentParser(description="Summarize observe alert records.")
    parser.add_argument("--limit", type=int, default=200, help="Number of alert records to inspect")
    parser.add_argument("--top", type=int, default=5, help="Number of rows to print per section")
    args = parser.parse_args()

    rows = load_alert_rows(settings.observe_alert_log_file, limit=max(1, args.limit))
    if not rows:
        print(f"No observe alert data found in {settings.observe_alert_log_file}")
        return 1

    print(f"Observe alert summary from {len(rows)} records")
    print(f"Source: {settings.observe_alert_log_file}")
    print()
    print_section("Latest alerts", latest_alerts(rows, limit=max(1, args.top)))
    print()
    print_section("Most frequent alerting tickers", frequent_tickers(rows, limit=max(1, args.top)))
    print()
    print_section("Alerts by reason", reason_counts(rows, limit=max(1, args.top)))
    print()
    print_section("Ticker first/last seen", ticker_timelines(rows, limit=max(1, args.top)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
