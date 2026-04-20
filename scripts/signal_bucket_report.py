#!/usr/bin/env python3
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from typing import Any

from kalshi_bot.signal_journal import load_recent_signal_entries


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Bucketed signal performance report")
    parser.add_argument("--limit", type=int, default=500, help="Recent journal rows to inspect")
    parser.add_argument("--ticker", default="", help="Optional ticker filter")
    return parser


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def bucket_edge(edge_bps: float) -> str:
    if edge_bps < 0:
        return "<0bps"
    if edge_bps < 25:
        return "0-25bps"
    if edge_bps < 50:
        return "25-50bps"
    if edge_bps < 100:
        return "50-100bps"
    return "100bps+"


def bucket_confidence(confidence: float) -> str:
    if confidence < 0.20:
        return "<0.20"
    if confidence < 0.30:
        return "0.20-0.30"
    if confidence < 0.40:
        return "0.30-0.40"
    return "0.40+"


def bucket_execution_quality(score: float) -> str:
    if score < 0.20:
        return "<0.20"
    if score < 0.40:
        return "0.20-0.40"
    if score < 0.60:
        return "0.40-0.60"
    return "0.60+"


def bucket_slippage(slippage_bps: float) -> str:
    if slippage_bps <= -50:
        return "<=-50bps"
    if slippage_bps < -10:
        return "-50 to -10bps"
    if slippage_bps <= 10:
        return "-10 to +10bps"
    if slippage_bps <= 50:
        return "+10 to +50bps"
    return ">+50bps"


def bucket_fill_speed(seconds: float) -> str:
    if seconds <= 0:
        return "unknown"
    if seconds < 5:
        return "<5s"
    if seconds < 30:
        return "5-30s"
    if seconds < 300:
        return "30s-5m"
    return "5m+"


def bucket_exit_speed(seconds: float) -> str:
    if seconds <= 0:
        return "unknown"
    if seconds < 60:
        return "<1m"
    if seconds < 900:
        return "1-15m"
    if seconds < 3600:
        return "15-60m"
    return "60m+"


def bucket_realized_return(value: float) -> str:
    if value <= -0.10:
        return "<=-10%"
    if value < 0:
        return "-10% to 0%"
    if value == 0:
        return "0%"
    if value <= 0.10:
        return "0% to +10%"
    return ">+10%"


def summarize_signals(rows: list[dict]) -> dict[str, dict]:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        signal_id = str(row.get("signal_id") or "")
        if not signal_id:
            continue
        grouped[signal_id].append(row)

    summary: dict[str, dict] = {}
    for signal_id, entries in grouped.items():
        entries = sorted(entries, key=lambda row: str(row.get("recorded_at") or ""))
        first = entries[0]
        latest = entries[-1]
        candidate = first.get("candidate") or latest.get("candidate") or {}
        signal_context = first.get("signal_context") or latest.get("signal_context") or {}
        tradeable_now = bool(
            signal_context.get("tradeable_now")
            or (first.get("orderbook_summary") or {}).get("tradeable")
            or (latest.get("orderbook_summary") or {}).get("tradeable")
        )
        stages = [str(entry.get("stage") or "") for entry in entries]
        latest_sync = latest.get("sync_summary") or {}
        latest_fill = next(
            (entry.get("sync_summary") or {} for entry in reversed(entries) if str(entry.get("stage") or "") == "fill_execution"),
            {},
        )
        summary[signal_id] = {
            "signal_id": signal_id,
            "ticker": str(latest.get("ticker") or first.get("ticker") or ""),
            "edge_bps": _safe_float(candidate.get("edge_bps")),
            "confidence": _safe_float(candidate.get("confidence")),
            "execution_quality_score": _safe_float(candidate.get("execution_quality_score")),
            "tradeable_now": tradeable_now,
            "stages": stages,
            "last_stage": stages[-1] if stages else "",
            "realized_pnl_dollars": _safe_float(latest_sync.get("realized_pnl_dollars")),
            "market_exposure_dollars": _safe_float(latest_sync.get("market_exposure_dollars")),
            "realized_return_ratio": _safe_float(latest_sync.get("realized_return_ratio")),
            "slippage_bps": _safe_float(latest_fill.get("slippage_bps")),
            "time_to_fill_seconds": _safe_float(latest_fill.get("time_to_fill_seconds")),
            "time_to_exit_seconds": _safe_float(latest_sync.get("time_to_exit_seconds")),
            "notes": str(latest.get("notes") or ""),
        }
    return summary


def status_label(signal: dict) -> str:
    stages = set(signal.get("stages") or [])
    if "live_order_submitted" in stages:
        return "submitted"
    if "live_order_preview" in stages or "executor_preview" in stages:
        return "previewed"
    if "live_order_blocked_readiness" in stages or "live_order_blocked_preflight" in stages:
        return "blocked"
    if "assist_queue_candidate" in stages:
        return "queued_only"
    return "other"


def print_bucket(title: str, counter: Counter[str]) -> None:
    print(title)
    if not counter:
        print("  none")
        return
    for label, count in counter.items():
        print(f"  {label}: {count}")


def print_status_by_bucket(title: str, signals: list[dict], bucket_fn, field: str) -> None:
    print(title)
    if not signals:
        print("  none")
        return
    grouped: dict[str, Counter[str]] = defaultdict(Counter)
    for signal in signals:
        bucket = bucket_fn(_safe_float(signal.get(field)))
        grouped[bucket][status_label(signal)] += 1
    for bucket, counts in grouped.items():
        parts = ", ".join(f"{status}={count}" for status, count in counts.items())
        print(f"  {bucket}: {parts}")


def print_execution_buckets(title: str, signals: list[dict], bucket_fn, field: str, *, predicate=None) -> None:
    print(title)
    if predicate is None:
        filtered = list(signals)
    else:
        filtered = [signal for signal in signals if predicate(signal)]
    if not filtered:
        print("  none")
        return
    grouped: dict[str, Counter[str]] = defaultdict(Counter)
    for signal in filtered:
        bucket = bucket_fn(_safe_float(signal.get(field)))
        grouped[bucket][status_label(signal)] += 1
    for bucket, counts in grouped.items():
        parts = ", ".join(f"{status}={count}" for status, count in counts.items())
        print(f"  {bucket}: {parts}")


def main() -> int:
    args = build_parser().parse_args()
    rows = load_recent_signal_entries(limit=max(1, args.limit))
    if args.ticker.strip():
        rows = [row for row in rows if str(row.get("ticker") or "") == args.ticker.strip()]
    if not rows:
        print("No signal journal entries found for that filter.")
        return 1

    signals = list(summarize_signals(rows).values())
    if not signals:
        print("No signal IDs found in the selected journal rows.")
        return 1

    status_counts = Counter(status_label(signal) for signal in signals)
    tradeable_counts = Counter("tradeable" if signal["tradeable_now"] else "not_tradeable" for signal in signals)

    print(f"Signals analyzed: {len(signals)}")
    print_bucket("By status", status_counts)
    print_bucket("By tradeability", tradeable_counts)
    print()
    print_status_by_bucket("Edge buckets", signals, bucket_edge, "edge_bps")
    print()
    print_status_by_bucket("Confidence buckets", signals, bucket_confidence, "confidence")
    print()
    print_status_by_bucket("Execution-quality buckets", signals, bucket_execution_quality, "execution_quality_score")
    print()
    print_execution_buckets(
        "Slippage buckets",
        signals,
        bucket_slippage,
        "slippage_bps",
        predicate=lambda signal: "fill_execution" in set(signal.get("stages") or []),
    )
    print()
    print_execution_buckets(
        "Fill-speed buckets",
        signals,
        bucket_fill_speed,
        "time_to_fill_seconds",
        predicate=lambda signal: _safe_float(signal.get("time_to_fill_seconds")) > 0,
    )
    print()
    print_execution_buckets(
        "Exit-speed buckets",
        signals,
        bucket_exit_speed,
        "time_to_exit_seconds",
        predicate=lambda signal: _safe_float(signal.get("time_to_exit_seconds")) > 0,
    )
    print()
    print_execution_buckets(
        "Realized-return buckets",
        signals,
        bucket_realized_return,
        "realized_return_ratio",
        predicate=lambda signal: "position_refresh" in set(signal.get("stages") or []),
    )
    print()
    print("Latest signals")
    for signal in signals[-10:]:
        print(
            f"  {signal['signal_id']} ticker={signal['ticker']} "
            f"edge={signal['edge_bps']:+.0f}bps conf={signal['confidence']:.2f} "
            f"xq={signal['execution_quality_score']:.2f} "
            f"status={status_label(signal)} tradeable={signal['tradeable_now']} "
            f"pnl={signal['realized_pnl_dollars']:+.2f} "
            f"slip={signal['slippage_bps']:+.1f}bps "
            f"fill_s={signal['time_to_fill_seconds']:.1f} "
            f"exit_s={signal['time_to_exit_seconds']:.1f}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
