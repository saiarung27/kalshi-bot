#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from repo_bootstrap import bootstrap_repo_python

bootstrap_repo_python(Path(__file__).resolve().parents[1])

from operator_dashboard import gather_dashboard
from kalshi_bot.config import settings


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


def _load_events(limit: int) -> list[dict[str, Any]]:
    path = settings.operator_dashboard_event_log_file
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


def _recent_events(events: list[dict[str, Any]], minutes: int) -> list[dict[str, Any]]:
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    filtered: list[dict[str, Any]] = []
    for event in events:
        recorded_at = _parse_recorded_at(str(event.get("recorded_at") or ""))
        if recorded_at is None or recorded_at < cutoff:
            continue
        filtered.append(event)
    return filtered


def load_recent_dashboard_events(*, limit: int, minutes: int) -> list[dict[str, Any]]:
    return _recent_events(_load_events(max(1, limit)), minutes=max(1, minutes))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Compact operator pulse view for recent dashboard changes.")
    parser.add_argument("--top", type=int, default=5, help="Current dashboard rows to inspect")
    parser.add_argument("--minutes", type=int, default=60, help="Recent event window")
    parser.add_argument("--event-limit", type=int, default=500, help="How many events to load from disk")
    parser.add_argument("--event-top", type=int, default=8, help="How many recent important events to show")
    parser.add_argument("--action-top", type=int, default=5, help="How many ranked action-board names to show")
    return parser


def _action_key(ticker: str, side: str) -> str:
    return f"{ticker}|{side.lower()}"


def build_attention_board(snapshot: dict[str, Any], events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    board: dict[str, dict[str, Any]] = {}

    def ensure_entry(ticker: str, side: str) -> dict[str, Any]:
        key = _action_key(ticker, side)
        if key not in board:
            board[key] = {
                "ticker": ticker,
                "side": side.lower(),
                "edge_bps": 0.0,
                "confidence": 0.0,
                "tradeable_now": False,
                "promotion_distance": 999.0,
                "history_samples": 0,
                "history_score": 0.0,
                "family_score": 0.0,
                "recent_event_priority": 0.0,
                "recent_event_count": 0,
                "change_types": set(),
                "blockers": set(),
                "reasons": [],
            }
        return board[key]

    for row in list(snapshot.get("queue_rows") or []):
        ticker = str(row.get("ticker") or "")
        candidate = row.get("candidate") or {}
        promotion = row.get("promotion") or {}
        history = promotion.get("history") or {}
        side = str(candidate.get("trade_side") or "yes").lower()
        if not ticker:
            continue
        entry = ensure_entry(ticker, side)
        entry["edge_bps"] = max(entry["edge_bps"], _safe_float(candidate.get("edge_bps")))
        entry["confidence"] = max(entry["confidence"], _safe_float(candidate.get("confidence")))
        entry["tradeable_now"] = entry["tradeable_now"] or bool(row.get("tradeable_now"))
        entry["promotion_distance"] = min(entry["promotion_distance"], _safe_float(promotion.get("distance")) or 999.0)
        entry["history_samples"] = max(entry["history_samples"], int(history.get("sample_count", 0) or 0))
        entry["history_score"] = max(entry["history_score"], _safe_float(history.get("effective_score")))
        entry["family_score"] = max(entry["family_score"], _safe_float(history.get("family_score")))
        entry["blockers"].update(promotion.get("blockers") or [])
        entry["reasons"].append("queue_leader")

    for row in list(snapshot.get("watch_rows") or []):
        ticker = str(row.get("ticker") or "")
        side = str(row.get("side") or "yes").lower()
        if not ticker:
            continue
        entry = ensure_entry(ticker, side)
        entry["confidence"] = max(entry["confidence"], _safe_float(row.get("confidence")))
        entry["tradeable_now"] = entry["tradeable_now"] or bool(row.get("tradeable_now"))
        entry["blockers"].update(row.get("blockers") or [])
        entry["reasons"].append("near_promotion_watch")

    for row in list(snapshot.get("promotion_rows") or []):
        ticker = str(row.get("ticker") or "")
        candidate = row.get("candidate") or {}
        promotion = row.get("promotion") or {}
        history = promotion.get("history") or {}
        side = str(candidate.get("trade_side") or "yes").lower()
        if not ticker:
            continue
        entry = ensure_entry(ticker, side)
        entry["edge_bps"] = max(entry["edge_bps"], _safe_float(candidate.get("edge_bps")))
        entry["confidence"] = max(entry["confidence"], _safe_float(candidate.get("confidence")))
        entry["tradeable_now"] = entry["tradeable_now"] or bool(row.get("tradeable_now"))
        entry["promotion_distance"] = min(entry["promotion_distance"], _safe_float(promotion.get("distance")) or 999.0)
        entry["history_samples"] = max(entry["history_samples"], int(history.get("sample_count", 0) or 0))
        entry["history_score"] = max(entry["history_score"], _safe_float(history.get("effective_score")))
        entry["family_score"] = max(entry["family_score"], _safe_float(history.get("family_score")))
        entry["blockers"].update(promotion.get("blockers") or [])
        entry["reasons"].append("close_to_live_capable")

    for event in events:
        ticker = str(event.get("ticker") or "")
        side = str(event.get("side") or "yes").lower()
        if not ticker:
            continue
        entry = ensure_entry(ticker, side)
        entry["recent_event_priority"] = max(entry["recent_event_priority"], _safe_float(event.get("priority_score")))
        entry["recent_event_count"] += 1
        change_type = str(event.get("change_type") or "")
        if change_type:
            entry["change_types"].add(change_type)
        entry["blockers"].update(event.get("blockers") or [])
        if str(event.get("section") or "") != "snapshot":
            entry["reasons"].append(f"recent_{str(event.get('section') or 'event')}_{change_type or 'change'}")

    ranked: list[dict[str, Any]] = []
    for entry in board.values():
        score = 0.0
        score += max(0.0, entry["edge_bps"]) * 0.35
        score += entry["confidence"] * 100.0
        score += entry["recent_event_priority"] * 0.6
        score += entry["history_score"] * 25.0
        score += entry["family_score"] * 15.0
        score += min(entry["history_samples"], 5) * 4.0
        if entry["tradeable_now"]:
            score += 35.0
        if entry["promotion_distance"] < 999.0:
            score += max(0.0, 25.0 - entry["promotion_distance"] * 4.0)
        blocker_penalty = 8.0 * len(entry["blockers"])
        if "not_tradeable_now" in entry["blockers"]:
            blocker_penalty += 10.0
        score -= blocker_penalty
        entry["attention_score"] = round(score, 2)
        entry["blockers"] = sorted(entry["blockers"])
        entry["change_types"] = sorted(entry["change_types"])
        deduped_reasons: list[str] = []
        for reason in entry["reasons"]:
            if reason not in deduped_reasons:
                deduped_reasons.append(reason)
        entry["reasons"] = deduped_reasons[:4]
        ranked.append(entry)

    ranked.sort(
        key=lambda row: (
            -_safe_float(row.get("attention_score")),
            not bool(row.get("tradeable_now")),
            _safe_float(row.get("promotion_distance")),
            -_safe_float(row.get("confidence")),
        )
    )
    return ranked


def latest_readiness_event(events: list[dict[str, Any]]) -> dict[str, Any] | None:
    readiness_events = [event for event in events if str(event.get("section") or "") == "readiness"]
    if not readiness_events:
        return None
    readiness_events.sort(key=lambda row: str(row.get("recorded_at") or ""))
    return readiness_events[-1]


def main() -> int:
    args = build_parser().parse_args()
    snapshot = gather_dashboard(top=max(1, args.top), minutes=max(1, args.minutes))
    events = _recent_events(_load_events(max(1, args.event_limit)), minutes=max(1, args.minutes))
    material_events = [event for event in events if str(event.get("section") or "") != "snapshot"]
    ranked_events = sorted(
        material_events or events,
        key=lambda row: (
            -_safe_float(row.get("priority_score")),
            str(row.get("recorded_at") or ""),
        ),
    )[: max(1, args.event_top)]
    action_board = build_attention_board(snapshot, events)
    readiness_event = latest_readiness_event(events)
    readiness = snapshot.get("readiness") or {}
    live_trades = snapshot.get("live_trades") or {}
    readiness_risk = (readiness.get("risk") or {}).get("summary") or {}
    readiness_gate = readiness.get("risk_gate") or {}

    print("Operator pulse")
    print(f"Window: last {max(1, args.minutes)}m")
    print()

    print("Readiness pulse")
    print(
        f"  env={readiness.get('env', settings.kalshi_env)} "
        f"ready={'yes' if readiness.get('ready') else 'no'} "
        f"kill_switch={'yes' if readiness_gate.get('kill_switch_enabled') else 'no'} "
        f"orders_last_hour={int(readiness_risk.get('orders_last_hour') or 0)} "
        f"reconcile_mismatches={int(readiness_risk.get('reconcile_mismatch_count') or 0)} "
        f"blockers={','.join(readiness_gate.get('blockers') or []) or 'none'}"
    )
    if readiness_event:
        print(
            f"  latest_event={readiness_event.get('recorded_at','')} "
            f"type={readiness_event.get('change_type','')} "
            f"risk_ok={readiness_event.get('risk_ok')} "
            f"kill_switch={readiness_event.get('kill_switch_enabled')}"
        )
    print()

    print("Live trade pulse")
    print(
        f"  active={int(live_trades.get('active_trades') or 0)} "
        f"open={int(live_trades.get('open_trades') or 0)} "
        f"pending_exit={int(live_trades.get('pending_exit_trades') or 0)} "
        f"cooldowns={len(live_trades.get('cooldowns') or {})}"
    )
    for row in list(live_trades.get("rows") or [])[: max(1, args.top)]:
        print(
            f"  {row.get('ticker','')} status={row.get('status','')} "
            f"entry={_safe_float(row.get('entry_price')):.3f} "
            f"mark={_safe_float(row.get('last_mark_price')):.3f} "
            f"pnl={_safe_float(row.get('unrealized_return_pct')):+.1f}% "
            f"exit_reason={row.get('exit_reason') or 'none'}"
        )
    if not list(live_trades.get("rows") or []):
        print("  none")
    print()

    print("Attention board")
    if not action_board:
        print("  none")
    else:
        for row in action_board[: max(1, args.action_top)]:
            print(
                f"  {row.get('ticker','')} side={str(row.get('side') or 'yes').upper()} "
                f"attention={_safe_float(row.get('attention_score')):.1f} "
                f"edge={_safe_float(row.get('edge_bps')):+.0f}bps "
                f"conf={_safe_float(row.get('confidence')):.2f} "
                f"tradeable={'yes' if row.get('tradeable_now') else 'no'} "
                f"distance={_safe_float(row.get('promotion_distance')):.2f} "
                f"reasons={','.join(row.get('reasons') or [])}"
            )
    print()

    queue_rows = list(snapshot.get("queue_rows") or [])
    print("Current leaders")
    if not queue_rows:
        print("  none")
    else:
        for row in queue_rows[: max(1, args.top)]:
            candidate = row.get("candidate") or {}
            promotion = row.get("promotion") or {}
            print(
                f"  {row.get('ticker','')} side={str(candidate.get('trade_side','yes')).upper()} "
                f"edge={_safe_float(candidate.get('edge_bps')):+.0f}bps "
                f"conf={_safe_float(candidate.get('confidence')):.2f} "
                f"distance={_safe_float(promotion.get('distance')):.2f} "
                f"tradeable={'yes' if row.get('tradeable_now') else 'no'}"
            )
    print()

    print("Recent important changes")
    if not ranked_events:
        print("  none")
    else:
        for event in ranked_events:
            print(
                f"  {event.get('recorded_at','')} {event.get('section','')} {event.get('change_type','')} "
                f"{event.get('ticker') or event.get('item','')} side={str(event.get('side') or 'yes').upper()} "
                f"priority={_safe_float(event.get('priority_score')):.1f} "
                f"edge={_safe_float(event.get('edge_bps')):+.0f}bps "
                f"conf={_safe_float(event.get('confidence')):.2f} "
                f"blockers={','.join(event.get('blockers') or [])}"
            )
    print()

    by_section: dict[str, int] = {}
    for event in events:
        section = str(event.get("section") or "unknown")
        by_section[section] = by_section.get(section, 0) + 1

    print("Event counts")
    for section, count in sorted(by_section.items()):
        print(f"  {section}={count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
