#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from kalshi_bot.config import settings
from operator_timeline import gather_timeline


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _parse_recorded_at(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _load_timeline_events(limit: int) -> list[dict[str, Any]]:
    path = settings.operator_timeline_log_file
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


def _recent_timeline_events(rows: list[dict[str, Any]], minutes: int) -> list[dict[str, Any]]:
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    filtered: list[dict[str, Any]] = []
    for row in rows:
        recorded_at = _parse_recorded_at(str(row.get("recorded_at") or ""))
        if recorded_at is None or recorded_at < cutoff:
            continue
        filtered.append(row)
    return filtered


def _focus_rows(minutes: int, limit: int, top: int) -> list[dict[str, Any]]:
    snapshot = gather_timeline(limit=max(1, limit), minutes=max(1, minutes), top=max(1, top), feed="all", ticker="")
    current_events = list(snapshot.get("events") or [])
    timeline_events = _recent_timeline_events(_load_timeline_events(max(1, limit)), minutes=max(1, minutes))

    by_ticker: dict[str, dict[str, Any]] = {}
    for row in current_events:
        ticker = str(row.get("ticker") or "")
        if not ticker:
            continue
        summary = by_ticker.setdefault(
            ticker,
            {
                "ticker": ticker,
                "feeds": set(),
                "attention_score": 0.0,
                "edge_bps": 0.0,
                "confidence": 0.0,
                "tradeable_now": False,
                "promotion_distance": 999.0,
                "blockers": set(),
                "recent_mentions": 0,
                "reasons": set(),
            },
        )
        feed = str(row.get("_feed") or "")
        if feed:
            summary["feeds"].add(feed)
        if feed == "attention":
            summary["attention_score"] = max(summary["attention_score"], _safe_float(row.get("attention_score")))
            summary["edge_bps"] = max(summary["edge_bps"], _safe_float(row.get("edge_bps")))
            summary["confidence"] = max(summary["confidence"], _safe_float(row.get("confidence")))
            summary["tradeable_now"] = summary["tradeable_now"] or bool(row.get("tradeable_now"))
            for reason in row.get("reasons") or []:
                summary["reasons"].add(str(reason))
        if feed == "promotion_watch":
            summary["promotion_distance"] = min(summary["promotion_distance"], _safe_float(row.get("promotion_distance")))
            summary["tradeable_now"] = summary["tradeable_now"] or bool(row.get("tradeable_now"))
            for blocker in row.get("blockers") or []:
                summary["blockers"].add(str(blocker))

    for ticker, summary in by_ticker.items():
        recent_mentions = 0
        for event in timeline_events:
            item = str(event.get("item") or "")
            if ticker in item:
                recent_mentions += 1
        summary["recent_mentions"] = recent_mentions
        summary["focus_score"] = (
            len(summary["feeds"]) * 30.0
            + summary["recent_mentions"] * 8.0
            + summary["attention_score"] * 0.7
            + max(0.0, summary["edge_bps"]) * 0.15
            + max(0.0, 20.0 - min(20.0, summary["promotion_distance"])) * 2.0
            + (12.0 if summary["tradeable_now"] else 0.0)
        )
    return sorted(
        by_ticker.values(),
        key=lambda row: (
            -_safe_float(row.get("focus_score")),
            -len(row.get("feeds") or []),
            -_safe_float(row.get("attention_score")),
            str(row.get("ticker") or ""),
        ),
    )[: max(1, top)]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Focused shortlist from the current operator timeline.")
    parser.add_argument("--minutes", type=int, default=240, help="Recent window to inspect")
    parser.add_argument("--limit", type=int, default=500, help="Max rows/events to load")
    parser.add_argument("--top", type=int, default=8, help="Rows to print")
    return parser


def gather_timeline_focus(minutes: int, limit: int, top: int) -> dict[str, Any]:
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "minutes": max(1, minutes),
        "limit": max(1, limit),
        "top": max(1, top),
        "rows": _focus_rows(minutes=max(1, minutes), limit=max(1, limit), top=max(1, top)),
    }


def render_timeline_focus(snapshot: dict[str, Any]) -> None:
    rows = list(snapshot.get("rows") or [])
    print("Operator timeline focus")
    print(f"Window: last {int(snapshot.get('minutes') or 0)}m")
    print(f"Loaded: {len(rows)}")
    print()

    if not rows:
        print("No focus names in the selected window.")
        return None

    for row in rows:
        blockers = ",".join(sorted(row.get("blockers") or [])[:3]) or "none"
        reasons = ",".join(sorted(row.get("reasons") or [])[:3]) or "none"
        feeds = ",".join(sorted(row.get("feeds") or [])) or "none"
        print(
            f"{row.get('ticker','')} focus={_safe_float(row.get('focus_score')):.1f} "
            f"feeds={feeds} mentions={int(row.get('recent_mentions') or 0)} "
            f"attn={_safe_float(row.get('attention_score')):.1f} "
            f"edge={_safe_float(row.get('edge_bps')):+.0f}bps "
            f"conf={_safe_float(row.get('confidence')):.2f} "
            f"tradeable={'yes' if row.get('tradeable_now') else 'no'} "
            f"distance={_safe_float(row.get('promotion_distance')):.1f} "
            f"reasons={reasons} blockers={blockers}"
        )
    return None


def main() -> int:
    args = build_parser().parse_args()
    snapshot = gather_timeline_focus(minutes=args.minutes, limit=args.limit, top=args.top)
    render_timeline_focus(snapshot)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
