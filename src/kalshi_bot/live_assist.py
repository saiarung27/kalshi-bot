from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from math import ceil
from pathlib import Path

from kalshi_bot.config import settings
from kalshi_bot.observe_memory import ObserveLiquidityMemory, summarize_memory_entry


def load_recent_jsonl(path: Path, limit: int) -> list[dict]:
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
                except Exception:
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


def filter_recent_rows(rows: list[dict], minutes: int) -> list[dict]:
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    filtered: list[dict] = []
    for row in rows:
        recorded_at = parse_recorded_at(str(row.get("recorded_at") or ""))
        if recorded_at is None:
            continue
        if recorded_at >= cutoff:
            filtered.append(row)
    return filtered


def collect_live_queue_candidates(
    *,
    delta_rows: list[dict],
    alert_rows: list[dict],
    top: int,
) -> list[dict]:
    by_ticker: dict[str, dict] = {}
    appearances: Counter[str] = Counter()
    improving_hits: Counter[str] = Counter()
    memory = ObserveLiquidityMemory()

    def consider(candidate: dict, *, source: str, delta_score: float = 0.0) -> None:
        ticker = str(candidate.get("market_ticker") or "")
        if not ticker:
            return
        score = candidate_queue_score(candidate, delta_score=delta_score, memory=memory)
        regime = str(candidate.get("market_regime") or "")
        payload = {
            "ticker": ticker,
            "candidate": candidate,
            "source": source,
            "queue_score": round(score, 2),
            "regime": regime,
        }
        existing = by_ticker.get(ticker)
        if existing is None or payload["queue_score"] > existing["queue_score"]:
            by_ticker[ticker] = payload
        appearances[ticker] += 1
        if delta_score > 0:
            improving_hits[ticker] += 1

    for row in delta_rows:
        for field in ("strongest_edge", "strongest_confidence"):
            candidate = row.get(field) or {}
            consider(candidate, source=field)
        for candidate in row.get("new_candidates", []):
            consider(candidate, source="new")
        for entry in row.get("improving_candidates", []):
            candidate = entry.get("candidate") or {}
            delta_score = float(entry.get("delta_score", 0.0) or 0.0)
            consider(candidate, source="improving", delta_score=delta_score)

    alerts_by_ticker: dict[str, list[dict]] = {}
    for row in alert_rows:
        candidate = row.get("candidate") or {}
        ticker = str(row.get("ticker") or candidate.get("market_ticker") or "")
        if not ticker:
            continue
        alerts_by_ticker.setdefault(ticker, []).append(row)

    ranked = sorted(by_ticker.values(), key=lambda row: row["queue_score"], reverse=True)
    enriched: list[dict] = []
    selection_limit = max(1, top * 10)
    for row in ranked[:selection_limit]:
        ticker = row["ticker"]
        alert_rows_for_ticker = alerts_by_ticker.get(ticker, [])
        latest_alert = alert_rows_for_ticker[-1] if alert_rows_for_ticker else {}
        reasons = latest_alert.get("reasons", [])
        row["alert_reasons"] = reasons
        row["latest_trend_score"] = float(latest_alert.get("trend_score", 0.0) or 0.0)
        row["appearances"] = appearances[ticker]
        row["improving_hits"] = improving_hits[ticker]
        row["has_recent_alert"] = bool(alert_rows_for_ticker)
        enriched.append(row)
    return enriched


def load_assisted_queue(top: int, *, minutes: int | None = None, limit: int = 200) -> list[dict]:
    minutes = settings.live_assist_queue_window_minutes if minutes is None else minutes
    delta_rows = filter_recent_rows(
        load_recent_jsonl(settings.observe_delta_log_file, limit=max(limit, top)),
        minutes,
    )
    alert_rows = filter_recent_rows(
        load_recent_jsonl(settings.observe_alert_log_file, limit=max(limit, top)),
        minutes,
    )
    return collect_live_queue_candidates(delta_rows=delta_rows, alert_rows=alert_rows, top=top)


def candidate_queue_score(
    candidate: dict,
    *,
    delta_score: float = 0.0,
    memory: ObserveLiquidityMemory | None = None,
) -> float:
    executable = bool(candidate.get("executable"))
    edge = float(candidate.get("edge_bps", 0.0) or 0.0)
    conf = float(candidate.get("confidence", 0.0) or 0.0)
    xq = float(candidate.get("execution_quality_score", 0.0) or 0.0)
    bid_support = float(candidate.get("bid_support_ratio", 0.0) or 0.0)
    entry_size = float(candidate.get("entry_ask_size", 0.0) or 0.0)
    exit_size = float(candidate.get("exit_bid_size", 0.0) or 0.0)
    entry_depth = float(candidate.get("entry_depth_contracts", 0.0) or 0.0)
    exit_depth = float(candidate.get("exit_depth_contracts", 0.0) or 0.0)
    side = str(candidate.get("trade_side") or "yes").lower()

    entry_size_score = min(1.0, entry_size / max(settings.live_assist_min_top_book_contracts, 1.0))
    exit_size_score = min(1.0, exit_size / max(settings.live_assist_min_top_book_contracts, 1.0))
    entry_depth_score = min(1.0, entry_depth / max(settings.live_assist_min_depth_contracts, 1.0))
    exit_depth_score = min(1.0, exit_depth / max(settings.live_assist_min_depth_contracts, 1.0))
    side_bonus = 5.0 if side == "no" else 0.0
    memory = memory or ObserveLiquidityMemory()
    ticker = str(candidate.get("market_ticker") or "")
    event_key = memory.event_key_for_ticker(ticker)
    market_memory = summarize_memory_entry(memory.get_market_entry(ticker, side=side))
    event_memory = summarize_memory_entry(memory.get_event_entry(event_key, side=side))
    memory_bonus = (market_memory["effective_score"] * 20.0) + (event_memory["effective_score"] * 15.0)
    memory_bonus += float(event_memory["tradable_family_score"]) * settings.live_assist_tradable_family_score_weight
    if event_memory["trust_label"] == "avoid":
        memory_bonus -= 10.0

    return (
        (140.0 if executable else 0.0)
        + edge
        + (conf * 100.0)
        + (xq * 140.0)
        + (bid_support * 60.0)
        + (entry_size_score * 20.0)
        + (exit_size_score * 30.0)
        + (entry_depth_score * 10.0)
        + (exit_depth_score * 20.0)
        + side_bonus
        + memory_bonus
        + delta_score
    )


def execution_history_gate(
    candidate: dict,
    *,
    memory: ObserveLiquidityMemory | None = None,
) -> dict[str, object]:
    memory = memory or ObserveLiquidityMemory()
    ticker = str(candidate.get("market_ticker") or "")
    side = str(candidate.get("trade_side") or "yes").lower()
    event_key = memory.event_key_for_ticker(ticker)
    market_memory = summarize_memory_entry(memory.get_market_entry(ticker, side=side))
    event_memory = summarize_memory_entry(memory.get_event_entry(event_key, side=side))

    market_samples = int(market_memory.get("samples", 0) or 0)
    event_samples = int(event_memory.get("samples", 0) or 0)
    sample_count = max(market_samples, event_samples)
    effective_score = max(
        float(market_memory.get("effective_score", 0.0) or 0.0),
        float(event_memory.get("effective_score", 0.0) or 0.0),
    )
    family_score = float(event_memory.get("tradable_family_score", 0.0) or 0.0)
    fills = max(
        int(market_memory.get("filled_hits", 0) or 0),
        int(event_memory.get("filled_hits", 0) or 0),
    )
    wins = max(
        int(market_memory.get("profitable_hits", 0) or 0),
        int(event_memory.get("profitable_hits", 0) or 0),
    )
    losses = max(
        int(market_memory.get("loss_hits", 0) or 0),
        int(event_memory.get("loss_hits", 0) or 0),
    )
    required = bool(settings.live_assist_require_execution_history)
    eligible = (
        (not required)
        or (
            sample_count >= settings.live_assist_min_execution_samples
            and effective_score >= settings.live_assist_min_execution_score
            and family_score >= settings.live_assist_min_tradable_family_score
        )
    )
    if wins + losses > 0 and wins < losses:
        eligible = False
    reason = "ok"
    if required and sample_count < settings.live_assist_min_execution_samples:
        reason = "insufficient_samples"
    elif required and effective_score < settings.live_assist_min_execution_score:
        reason = "execution_score_too_low"
    elif required and family_score < settings.live_assist_min_tradable_family_score:
        reason = "family_score_too_low"
    elif wins + losses > 0 and wins < losses:
        reason = "losses_exceed_wins"
    return {
        "eligible": bool(eligible),
        "required": required,
        "reason": reason,
        "sample_count": sample_count,
        "effective_score": round(effective_score, 4),
        "family_score": round(family_score, 4),
        "fills": fills,
        "wins": wins,
        "losses": losses,
    }


def promotion_status(
    candidate: dict,
    *,
    tradeable_now: bool,
    memory: ObserveLiquidityMemory | None = None,
) -> dict[str, object]:
    history = execution_history_gate(candidate, memory=memory)
    blockers: list[str] = []
    distance = 0.0
    edge_bps = float(candidate.get("edge_bps", 0.0) or 0.0)
    if not tradeable_now:
        blockers.append("not_tradeable_now")
        distance += 2.0

    edge_gap = max(0.0, settings.live_assist_min_edge_bps - edge_bps)
    if edge_gap > 0:
        blockers.append(f"edge+{max(1, ceil(edge_gap))}bps")
        distance += edge_gap / 25.0

    samples = int(history.get("sample_count", 0) or 0)
    sample_gap = max(0, settings.live_assist_min_execution_samples - samples)
    if sample_gap > 0:
        blockers.append(f"samples+{sample_gap}")
        distance += sample_gap * 0.75

    execution_gap = max(0.0, settings.live_assist_min_execution_score - float(history.get("effective_score", 0.0) or 0.0))
    if execution_gap > 0:
        blockers.append(f"exec_score+{execution_gap:.2f}")
        distance += execution_gap * 10.0

    family_gap = max(0.0, settings.live_assist_min_tradable_family_score - float(history.get("family_score", 0.0) or 0.0))
    if family_gap > 0:
        blockers.append(f"family_score+{family_gap:.2f}")
        distance += family_gap * 10.0

    if int(history.get("losses", 0) or 0) > int(history.get("wins", 0) or 0):
        blockers.append("wins_below_losses")
        distance += 1.5

    blockers = list(dict.fromkeys(blockers))
    live_capable_now = bool(
        tradeable_now
        and history.get("eligible")
        and edge_bps >= settings.live_assist_min_edge_bps
    )
    if not blockers:
        blockers = ["live_capable_now"]
    return {
        "live_capable_now": live_capable_now,
        "blockers": blockers,
        "distance": round(distance, 3),
        "history": history,
        "edge_bps": round(edge_bps, 2),
        "edge_threshold_bps": round(settings.live_assist_min_edge_bps, 2),
    }
