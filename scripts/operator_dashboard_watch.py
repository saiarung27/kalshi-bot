#!/usr/bin/env python3
from __future__ import annotations

import argparse
import time
from datetime import datetime, timezone
from typing import Any

from kalshi_bot.config import settings
from kalshi_bot.utils.persistence import append_jsonl
from operator_dashboard import gather_dashboard, render_dashboard


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _queue_signature(rows: list[dict[str, Any]]) -> list[str]:
    result: list[str] = []
    for row in rows:
        candidate = row.get("candidate") or {}
        result.append(
            "|".join(
                [
                    str(row.get("ticker") or ""),
                    str(candidate.get("trade_side") or ""),
                    f"{float(candidate.get('edge_bps', 0.0) or 0.0):.1f}",
                    f"{float(candidate.get('confidence', 0.0) or 0.0):.3f}",
                    f"{float((row.get('promotion') or {}).get('distance', 0.0) or 0.0):.3f}",
                ]
            )
        )
    return result


def _queue_index(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    index: dict[str, dict[str, Any]] = {}
    for row in rows:
        candidate = row.get("candidate") or {}
        signature = "|".join(
            [
                str(row.get("ticker") or ""),
                str(candidate.get("trade_side") or ""),
                f"{_safe_float(candidate.get('edge_bps')):.1f}",
                f"{_safe_float(candidate.get('confidence')):.3f}",
                f"{_safe_float((row.get('promotion') or {}).get('distance')):.3f}",
            ]
        )
        index[signature] = row
    return index


def _watch_signature(rows: list[dict[str, Any]]) -> list[str]:
    return [
        "|".join(
            [
                str(row.get("ticker") or ""),
                ",".join(row.get("blockers") or []),
            ]
        )
        for row in rows
    ]


def _watch_index(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    index: dict[str, dict[str, Any]] = {}
    for row in rows:
        signature = "|".join(
            [
                str(row.get("ticker") or ""),
                ",".join(row.get("blockers") or []),
            ]
        )
        index[signature] = row
    return index


def _promotion_signature(rows: list[dict[str, Any]]) -> list[str]:
    result: list[str] = []
    for row in rows:
        promotion = row.get("promotion") or {}
        result.append(
            "|".join(
                [
                    str(row.get("ticker") or ""),
                    ",".join(promotion.get("blockers") or []),
                    f"{float(promotion.get('distance', 0.0) or 0.0):.3f}",
                ]
            )
        )
    return result


def _promotion_index(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    index: dict[str, dict[str, Any]] = {}
    for row in rows:
        promotion = row.get("promotion") or {}
        signature = "|".join(
            [
                str(row.get("ticker") or ""),
                ",".join(promotion.get("blockers") or []),
                f"{_safe_float(promotion.get('distance')):.3f}",
            ]
        )
        index[signature] = row
    return index


def _build_event_payload(section: str, row: dict[str, Any], item: str) -> dict[str, Any]:
    candidate = row.get("candidate") or {}
    promotion = row.get("promotion") or {}
    history = promotion.get("history") or {}
    blockers = promotion.get("blockers") or row.get("blockers") or []
    payload = {
        "item": item,
        "ticker": row.get("ticker"),
        "side": str(candidate.get("trade_side") or row.get("side") or "yes").lower(),
        "edge_bps": round(_safe_float(candidate.get("edge_bps")), 2),
        "confidence": round(_safe_float(candidate.get("confidence")), 4),
        "execution_quality_score": round(_safe_float(candidate.get("execution_quality_score")), 4),
        "queue_score": round(_safe_float(row.get("queue_score")), 2),
        "promotion_distance": round(_safe_float(promotion.get("distance")), 4),
        "tradeable_now": bool(row.get("tradeable_now")),
        "live_capable_now": bool(promotion.get("live_capable_now")),
        "history_samples": int(history.get("sample_count", 0) or 0),
        "history_score": round(_safe_float(history.get("effective_score")), 4),
        "family_score": round(_safe_float(history.get("family_score")), 4),
        "blockers": list(blockers),
    }
    priority = abs(payload["edge_bps"]) * 0.1 + payload["confidence"] * 100.0 + payload["history_score"] * 20.0
    if section == "watch":
        priority += 20.0
    if section == "promotion":
        priority += max(0.0, 30.0 - payload["promotion_distance"] * 5.0)
    if payload["tradeable_now"]:
        priority += 25.0
    if payload["live_capable_now"]:
        priority += 50.0
    payload["priority_score"] = round(priority, 2)
    return payload


def collect_changes(current: dict[str, Any], previous: dict[str, Any] | None) -> list[dict[str, Any]]:
    if previous is None:
        return [{"section": "snapshot", "change_type": "initial", "item": "initial snapshot"}]

    events: list[dict[str, Any]] = []
    sections = [
        (
            "queue",
            _queue_signature(current.get("queue_rows") or []),
            _queue_signature(previous.get("queue_rows") or []),
            _queue_index(current.get("queue_rows") or []),
            _queue_index(previous.get("queue_rows") or []),
        ),
        (
            "watch",
            _watch_signature(current.get("watch_rows") or []),
            _watch_signature(previous.get("watch_rows") or []),
            _watch_index(current.get("watch_rows") or []),
            _watch_index(previous.get("watch_rows") or []),
        ),
        (
            "promotion",
            _promotion_signature(current.get("promotion_rows") or []),
            _promotion_signature(previous.get("promotion_rows") or []),
            _promotion_index(current.get("promotion_rows") or []),
            _promotion_index(previous.get("promotion_rows") or []),
        ),
    ]
    for label, current_sig, previous_sig, current_index, previous_index in sections:
        added = [item for item in current_sig if item not in previous_sig]
        removed = [item for item in previous_sig if item not in current_sig]
        for item in added:
            row = current_index.get(item) or {}
            event = {"section": label, "change_type": "added"}
            event.update(_build_event_payload(label, row, item))
            events.append(event)
        for item in removed:
            row = previous_index.get(item) or {}
            event = {"section": label, "change_type": "removed"}
            event.update(_build_event_payload(label, row, item))
            events.append(event)
    return events


def print_changes(changes: list[dict[str, Any]]) -> None:
    if not changes:
        print("Changes since last refresh")
        print("  no material changes")
        return

    print("Changes since last refresh")
    grouped: dict[tuple[str, str], list[str]] = {}
    for change in changes:
        key = (str(change.get("section") or ""), str(change.get("change_type") or ""))
        grouped.setdefault(key, []).append(str(change.get("item") or ""))

    if ("snapshot", "initial") in grouped:
        print("  initial snapshot")
        return

    for (section, change_type), items in grouped.items():
        print(f"  {section} {change_type}={len(items)}")
        marker = "+" if change_type == "added" else "-"
        for item in items[:3]:
            print(f"    {marker} {item}")


def log_changes(snapshot: dict[str, Any], changes: list[dict[str, Any]]) -> None:
    if not changes:
        return
    generated_at = str(snapshot.get("generated_at") or datetime.now(timezone.utc).isoformat())
    for change in changes:
        append_jsonl(
            str(settings.operator_dashboard_event_log_file),
            {
                "recorded_at": generated_at,
                "section": change.get("section"),
                "change_type": change.get("change_type"),
                "item": change.get("item"),
                "ticker": change.get("ticker"),
                "side": change.get("side"),
                "edge_bps": change.get("edge_bps"),
                "confidence": change.get("confidence"),
                "execution_quality_score": change.get("execution_quality_score"),
                "queue_score": change.get("queue_score"),
                "promotion_distance": change.get("promotion_distance"),
                "tradeable_now": change.get("tradeable_now"),
                "live_capable_now": change.get("live_capable_now"),
                "history_samples": change.get("history_samples"),
                "history_score": change.get("history_score"),
                "family_score": change.get("family_score"),
                "blockers": change.get("blockers"),
                "priority_score": change.get("priority_score"),
                "minutes": snapshot.get("minutes"),
                "top": snapshot.get("top"),
            },
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Refresh the operator dashboard in a loop and highlight changes.")
    parser.add_argument("--top", type=int, default=5, help="Rows to show per section")
    parser.add_argument("--minutes", type=int, default=30, help="Recent window to inspect")
    parser.add_argument("--interval", type=float, default=10.0, help="Refresh interval in seconds")
    parser.add_argument("--max-cycles", type=int, default=0, help="Optional max refresh cycles; 0 means forever")
    parser.add_argument("--no-log", action="store_true", help="Do not append change events to the dashboard event log")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    cycle = 0
    previous: dict[str, Any] | None = None

    while True:
        cycle += 1
        snapshot = gather_dashboard(top=max(1, args.top), minutes=max(1, args.minutes))
        print(f"\n{'=' * 22} DASHBOARD CYCLE {cycle} {'=' * 22}")
        print(f"Refreshed at {datetime.now(timezone.utc).isoformat()}")
        render_dashboard(snapshot)
        print()
        changes = collect_changes(snapshot, previous)
        print_changes(changes)
        if not args.no_log:
            log_changes(snapshot, changes)
        previous = snapshot

        if args.max_cycles > 0 and cycle >= args.max_cycles:
            break
        time.sleep(max(1.0, float(args.interval)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
