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


def _readiness_signature(snapshot: dict[str, Any]) -> list[str]:
    readiness = snapshot.get("readiness") or {}
    risk = readiness.get("risk") or {}
    risk_summary = risk.get("summary") or {}
    risk_gate = readiness.get("risk_gate") or {}
    return [
        "|".join(
            [
                str(readiness.get("env") or ""),
                str(bool(readiness.get("ready"))).lower(),
                str(bool(risk.get("ok"))).lower(),
                str(bool(risk_gate.get("kill_switch_enabled"))).lower(),
                ",".join(risk_gate.get("blockers") or []),
                ",".join(risk_gate.get("reconcile_reasons") or []),
                str(int(risk_summary.get("reconcile_mismatch_count") or 0)),
            ]
        )
    ]


def _readiness_index(snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
    signature = _readiness_signature(snapshot)[0]
    return {
        signature: {
            "item": "live_readiness",
            "readiness": snapshot.get("readiness") or {},
        }
    }


def _build_event_payload(section: str, row: dict[str, Any], item: str) -> dict[str, Any]:
    if section == "readiness":
        readiness = row.get("readiness") or {}
        risk = readiness.get("risk") or {}
        risk_summary = risk.get("summary") or {}
        risk_gate = readiness.get("risk_gate") or {}
        blockers = list(risk_gate.get("blockers") or [])
        payload = {
            "item": item,
            "ticker": "",
            "side": "",
            "edge_bps": 0.0,
            "confidence": 0.0,
            "execution_quality_score": 0.0,
            "queue_score": 0.0,
            "promotion_distance": 0.0,
            "tradeable_now": False,
            "live_capable_now": bool(readiness.get("ready")),
            "history_samples": 0,
            "history_score": 0.0,
            "family_score": 0.0,
            "blockers": blockers,
            "ready_for_live_trading": bool(readiness.get("ready")),
            "risk_ok": bool(risk.get("ok")),
            "kill_switch_enabled": bool(risk_gate.get("kill_switch_enabled")),
            "kill_switch_reason": str(risk_gate.get("kill_switch_reason") or ""),
            "reconcile_mismatch_count": int(risk_summary.get("reconcile_mismatch_count") or 0),
            "reconcile_reasons": list(risk_gate.get("reconcile_reasons") or []),
            "orders_last_hour": int(risk_summary.get("orders_last_hour") or 0),
            "open_positions": int(risk_summary.get("open_positions") or 0),
            "open_orders": int(risk_summary.get("open_like_orders") or 0),
            "daily_loss_dollars": round(_safe_float(risk_summary.get("daily_loss_dollars")), 4),
        }
        priority = 40.0 + (25.0 * len(blockers)) + (15.0 * payload["reconcile_mismatch_count"])
        if payload["kill_switch_enabled"]:
            priority += 50.0
        if not payload["ready_for_live_trading"]:
            priority += 35.0
        payload["priority_score"] = round(priority, 2)
        return payload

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
            "readiness",
            _readiness_signature(current),
            _readiness_signature(previous),
            _readiness_index(current),
            _readiness_index(previous),
        ),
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


def _readiness_alert_candidate(snapshot: dict[str, Any]) -> dict[str, Any] | None:
    readiness = snapshot.get("readiness") or {}
    risk = readiness.get("risk") or {}
    risk_summary = risk.get("summary") or {}
    risk_gate = readiness.get("risk_gate") or {}
    blockers = list(risk_gate.get("blockers") or [])
    ready = bool(readiness.get("ready"))
    kill_switch_enabled = bool(risk_gate.get("kill_switch_enabled"))
    reconcile_mismatch_count = int(risk_summary.get("reconcile_mismatch_count") or 0)
    if ready and not kill_switch_enabled and not blockers and reconcile_mismatch_count <= 0:
        return None
    return {
        "ready_for_live_trading": ready,
        "risk_ok": bool(risk.get("ok")),
        "kill_switch_enabled": kill_switch_enabled,
        "reconcile_mismatch_count": reconcile_mismatch_count,
        "orders_last_hour": int(risk_summary.get("orders_last_hour") or 0),
        "blockers": blockers,
        "priority_score": round(
            40.0
            + (25.0 * len(blockers))
            + (15.0 * reconcile_mismatch_count)
            + (50.0 if kill_switch_enabled else 0.0)
            + (35.0 if not ready else 0.0),
            2,
        ),
    }


def _readiness_alert_key(alert: dict[str, Any]) -> str:
    return "|".join(
        [
            str(bool(alert.get("ready_for_live_trading"))).lower(),
            str(bool(alert.get("risk_ok"))).lower(),
            str(bool(alert.get("kill_switch_enabled"))).lower(),
            str(int(alert.get("reconcile_mismatch_count") or 0)),
            str(int(alert.get("orders_last_hour") or 0)),
            ",".join(alert.get("blockers") or []),
        ]
    )


def emit_readiness_alerts(
    snapshot: dict[str, Any],
    *,
    cooldown_seconds: int,
    state: dict[str, Any],
    no_log: bool,
) -> None:
    alert = _readiness_alert_candidate(snapshot)
    last_key = str(state.get("last_key") or "")
    now_ts = time.monotonic()
    if alert is None:
        if last_key:
            print("[readiness-recovered] all live-readiness blockers cleared")
        state.clear()
        return

    key = _readiness_alert_key(alert)
    last_emitted_at = float(state.get("last_emitted_at") or 0.0)
    reminder = key == last_key
    if reminder and now_ts - last_emitted_at < max(1, cooldown_seconds):
        return

    blockers = ",".join(alert.get("blockers") or []) or "none"
    label = "readiness-reminder" if reminder else "readiness-alert"
    print(
        f"[{label}] "
        f"ready={alert.get('ready_for_live_trading')} "
        f"risk_ok={alert.get('risk_ok')} "
        f"kill_switch={alert.get('kill_switch_enabled')} "
        f"orders_last_hour={int(alert.get('orders_last_hour') or 0)} "
        f"reconcile_mismatches={int(alert.get('reconcile_mismatch_count') or 0)} "
        f"blockers={blockers}"
    )
    state["last_key"] = key
    state["last_emitted_at"] = now_ts
    if no_log:
        return
    append_jsonl(
        str(settings.operator_attention_alert_log_file),
        {
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "ticker": "LIVE_READINESS",
            "side": "",
            "attention_score": round(float(alert.get("priority_score") or 0.0), 2),
            "edge_bps": 0.0,
            "confidence": 1.0,
            "tradeable_now": False,
            "promotion_distance": 0.0,
            "history_samples": 0,
            "history_score": 0.0,
            "family_score": 0.0,
            "recent_event_priority": alert.get("priority_score"),
            "recent_event_count": 1,
            "change_types": [label],
            "blockers": alert.get("blockers") or [],
            "reasons": [
                label.replace("-", "_"),
                f"ready={str(bool(alert.get('ready_for_live_trading'))).lower()}",
                f"kill_switch={str(bool(alert.get('kill_switch_enabled'))).lower()}",
            ],
            "kind": "readiness_alert",
            "risk_ok": bool(alert.get("risk_ok")),
            "kill_switch_enabled": bool(alert.get("kill_switch_enabled")),
            "orders_last_hour": int(alert.get("orders_last_hour") or 0),
            "reconcile_mismatch_count": int(alert.get("reconcile_mismatch_count") or 0),
        },
    )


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
                "ready_for_live_trading": change.get("ready_for_live_trading"),
                "risk_ok": change.get("risk_ok"),
                "kill_switch_enabled": change.get("kill_switch_enabled"),
                "kill_switch_reason": change.get("kill_switch_reason"),
                "reconcile_mismatch_count": change.get("reconcile_mismatch_count"),
                "reconcile_reasons": change.get("reconcile_reasons"),
                "orders_last_hour": change.get("orders_last_hour"),
                "open_positions": change.get("open_positions"),
                "open_orders": change.get("open_orders"),
                "daily_loss_dollars": change.get("daily_loss_dollars"),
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
    parser.add_argument(
        "--readiness-alert-cooldown-seconds",
        type=int,
        default=settings.operator_readiness_alert_cooldown_seconds,
        help="Cooldown before repeating an unresolved readiness alert",
    )
    parser.add_argument("--no-log", action="store_true", help="Do not append change events to the dashboard event log")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    cycle = 0
    previous: dict[str, Any] | None = None
    readiness_alert_state: dict[str, Any] = {}

    while True:
        cycle += 1
        snapshot = gather_dashboard(top=max(1, args.top), minutes=max(1, args.minutes))
        print(f"\n{'=' * 22} DASHBOARD CYCLE {cycle} {'=' * 22}")
        print(f"Refreshed at {datetime.now(timezone.utc).isoformat()}")
        render_dashboard(snapshot)
        print()
        changes = collect_changes(snapshot, previous)
        print_changes(changes)
        emit_readiness_alerts(
            snapshot,
            cooldown_seconds=max(1, int(args.readiness_alert_cooldown_seconds)),
            state=readiness_alert_state,
            no_log=bool(args.no_log),
        )
        if not args.no_log:
            log_changes(snapshot, changes)
        previous = snapshot

        if args.max_cycles > 0 and cycle >= args.max_cycles:
            break
        time.sleep(max(1.0, float(args.interval)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
