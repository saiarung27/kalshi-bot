#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from kalshi_bot.config import settings


def _parse_recorded_at(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _safe_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _feed_specs() -> dict[str, Path]:
    return {
        "dashboard": settings.operator_dashboard_event_log_file,
        "attention": settings.operator_attention_alert_log_file,
        "attention_trend": settings.operator_attention_trend_log_file,
        "attention_overview": settings.operator_attention_overview_log_file,
        "control_center": settings.operator_control_center_log_file,
        "control_pulse": settings.operator_control_center_pulse_log_file,
        "brief": settings.operator_brief_log_file,
        "next_actions": settings.operator_next_actions_log_file,
        "promotion_watch": settings.live_capable_watch_log_file,
    }


def _load_feed_rows(path: Path, limit: int) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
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


def _matches_ticker(row: dict[str, Any], ticker_filter: str) -> bool:
    if not ticker_filter:
        return True
    ticker = str(row.get("ticker") or "")
    item = str(row.get("item") or "")
    return ticker_filter in ticker or ticker_filter in item


def _normalize_summary(feed: str, row: dict[str, Any]) -> str:
    if feed == "attention":
        ticker = str(row.get("ticker") or "-")
        side = str(row.get("side") or "yes").upper()
        score = _safe_float(row.get("attention_score"))
        edge = _safe_float(row.get("edge_bps"))
        conf = _safe_float(row.get("confidence"))
        reasons = ",".join((row.get("reasons") or [])[:3]) or "none"
        tradeable = "yes" if row.get("tradeable_now") else "no"
        return (
            f"{ticker} side={side} score={score:.1f} edge={edge:+.0f}bps "
            f"conf={conf:.2f} tradeable={tradeable} reasons={reasons}"
        )

    if feed == "attention_trend":
        ticker = str(row.get("ticker") or "-")
        direction = str(row.get("direction") or row.get("change_type") or "unknown")
        delta = _safe_float(row.get("attention_delta") or row.get("delta"))
        latest = _safe_float(row.get("latest_attention_score") or row.get("latest_score"))
        return f"{ticker} direction={direction} delta={delta:+.1f} latest={latest:.1f}"

    if feed == "promotion_watch":
        ticker = str(row.get("ticker") or "-")
        side = str(row.get("side") or "yes").upper()
        blockers = ",".join((row.get("blockers") or [])[:4]) or "none"
        distance = _safe_float(row.get("promotion_distance"))
        tradeable = "yes" if row.get("tradeable_now") else "no"
        return f"{ticker} side={side} distance={distance:.1f} tradeable={tradeable} blockers={blockers}"

    if feed in {"dashboard", "attention_overview", "control_center", "brief", "next_actions"}:
        section = str(row.get("section") or "snapshot")
        change_type = str(row.get("change_type") or "update")
        item = str(row.get("item") or "n/a")
        ticker = str(row.get("ticker") or "")
        extras: list[str] = []
        if ticker:
            extras.append(f"ticker={ticker}")
        if row.get("priority_score") is not None:
            extras.append(f"priority={_safe_float(row.get('priority_score')):.1f}")
        if row.get("promotion_distance") is not None:
            extras.append(f"distance={_safe_float(row.get('promotion_distance')):.1f}")
        return " ".join(part for part in [f"{section}/{change_type}", item, *extras] if part)

    if feed == "control_pulse":
        section = str(row.get("section") or "snapshot")
        change_type = str(row.get("change_type") or "update")
        item = str(row.get("item") or "n/a")
        headline = row.get("headline")
        headline_text = ""
        if isinstance(headline, list) and headline:
            headline_text = f"headline={','.join(str(_safe_int(value)) for value in headline)}"
        return " ".join(part for part in [f"{section}/{change_type}", item, headline_text] if part)

    return str(row.get("item") or row.get("ticker") or row.get("change_type") or "event")


def _collect_events(limit: int, minutes: int, feed_filter: str, ticker_filter: str) -> list[dict[str, Any]]:
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    events: list[dict[str, Any]] = []
    for feed, path in _feed_specs().items():
        if feed_filter != "all" and feed != feed_filter:
            continue
        for row in _load_feed_rows(path, max(1, limit)):
            recorded_at_raw = str(row.get("recorded_at") or "")
            recorded_at = _parse_recorded_at(recorded_at_raw)
            if recorded_at is None or recorded_at < cutoff:
                continue
            if not _matches_ticker(row, ticker_filter):
                continue
            event = dict(row)
            event["_feed"] = feed
            event["_recorded_at"] = recorded_at
            event["_summary"] = _normalize_summary(feed, row)
            events.append(event)
    events.sort(key=lambda row: (row["_recorded_at"], str(row.get("_feed") or "")))
    return events


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Review a chronological timeline across operator event feeds.")
    parser.add_argument("--limit", type=int, default=500, help="Max rows to load per feed")
    parser.add_argument("--minutes", type=int, default=240, help="Only show rows from the recent window")
    parser.add_argument("--top", type=int, default=40, help="Timeline rows to print")
    parser.add_argument(
        "--feed",
        choices=[
            "all",
            "dashboard",
            "attention",
            "attention_trend",
            "attention_overview",
            "control_center",
            "control_pulse",
            "brief",
            "next_actions",
            "promotion_watch",
        ],
        default="all",
        help="Optional single-feed filter",
    )
    parser.add_argument("--ticker", default="", help="Optional ticker substring filter")
    return parser


def gather_timeline(limit: int, minutes: int, top: int, feed: str, ticker: str) -> dict[str, Any]:
    minutes = max(1, minutes)
    top = max(1, top)
    ticker_filter = str(ticker or "").strip()
    events = _collect_events(
        limit=max(1, limit),
        minutes=minutes,
        feed_filter=feed,
        ticker_filter=ticker_filter,
    )
    counts: dict[str, int] = {}
    for row in events:
        feed_name = str(row.get("_feed") or "")
        counts[feed_name] = counts.get(feed_name, 0) + 1
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "limit": max(1, limit),
        "minutes": minutes,
        "top": top,
        "feed": feed,
        "ticker": ticker_filter,
        "events": events,
        "counts": counts,
    }


def render_timeline(snapshot: dict[str, Any]) -> None:
    events = list(snapshot.get("events") or [])
    minutes = int(snapshot.get("minutes") or 0)
    feed = str(snapshot.get("feed") or "all")
    ticker_filter = str(snapshot.get("ticker") or "")
    top = int(snapshot.get("top") or 0)

    print("Operator timeline")
    print(f"Window: last {minutes}m")
    print(f"Feed: {feed}")
    if ticker_filter:
        print(f"Ticker: {ticker_filter}")
    print(f"Loaded: {len(events)}")
    print()

    if not events:
        print("No operator timeline events in the selected window.")
        return 0

    for row in events[-max(1, top):]:
        print(f"{row.get('recorded_at','')} [{row.get('_feed','')}] {row.get('_summary','')}")

    print()
    print("Counts by feed")
    counts = dict(snapshot.get("counts") or {})
    for feed_name, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        print(f"  {feed_name}={count}")
    return None


def main() -> int:
    args = build_parser().parse_args()
    snapshot = gather_timeline(
        limit=args.limit,
        minutes=args.minutes,
        top=args.top,
        feed=args.feed,
        ticker=args.ticker,
    )
    render_timeline(snapshot)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
