#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from pathlib import Path

from kalshi_bot.config import settings
from kalshi_bot.engine import KalshiResearchEngine
from kalshi_bot.models import ResearchCandidate
from kalshi_bot.utils.persistence import atomic_write_json


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Rebuild durable near-miss family memory from historical logs.")
    parser.add_argument("--limit", type=int, default=1000, help="Max recent rows to load from each feed")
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


def candidate_from_row(row: dict) -> ResearchCandidate | None:
    ticker = str(row.get("market_ticker") or "").strip()
    if not ticker:
        return None
    entry_price = float(row.get("entry_price", 0.0) or 0.0)
    exit_price = float(row.get("exit_price", 0.0) or 0.0)
    yes_bid = float(row.get("yes_bid", 0.0) or 0.0)
    yes_ask = float(row.get("yes_ask", 0.0) or 0.0)
    return ResearchCandidate(
        market_ticker=ticker,
        title=str(row.get("title") or ""),
        strategy=str(row.get("strategy") or row.get("strategy_name") or "rebuild"),
        market_regime=str(row.get("market_regime") or "rebuild"),
        trade_side=str(row.get("trade_side") or "yes"),
        thesis=str(row.get("thesis") or row.get("title") or ""),
        last_price=float(row.get("last_price", 0.0) or 0.0),
        yes_bid=yes_bid,
        yes_ask=yes_ask,
        volume=float(row.get("volume", 0.0) or 0.0),
        spread=float(row.get("spread", max(0.0, yes_ask - yes_bid)) or 0.0),
        inferred_true_probability=float(
            row.get("inferred_true_probability", row.get("implied_true_probability", 0.0)) or 0.0
        ),
        side_probability=float(row.get("side_probability", 0.0) or 0.0),
        confidence=float(row.get("confidence", 0.0) or 0.0),
        edge_bps=float(row.get("edge_bps", 0.0) or 0.0),
        expected_value_per_contract=float(row.get("expected_value_per_contract", 0.0) or 0.0),
        entry_price=float(row.get("entry_price", 0.0) or 0.0),
        exit_price=exit_price,
        target_exit_price=float(row.get("target_exit_price", 0.0) or 0.0),
        stop_loss_price=float(row.get("stop_loss_price", 0.0) or 0.0),
        executable=bool(row.get("executable", False)),
        execution_quality_score=float(row.get("execution_quality_score", 0.0) or 0.0),
        liquidity_score=float(row.get("liquidity_score", 0.0) or 0.0),
        exit_feasibility_score=float(row.get("exit_feasibility_score", 0.0) or 0.0),
        bid_support_ratio=float(row.get("bid_support_ratio", 0.0) or 0.0),
        entry_ask_size=float(row.get("entry_ask_size", row.get("implied_yes_ask_size", 0.0)) or 0.0),
        exit_bid_size=float(row.get("exit_bid_size", row.get("best_yes_bid_size", 0.0)) or 0.0),
        entry_depth_contracts=float(row.get("entry_depth_contracts", row.get("no_depth_contracts", 0.0)) or 0.0),
        exit_depth_contracts=float(row.get("exit_depth_contracts", row.get("yes_depth_contracts", 0.0)) or 0.0),
        best_yes_bid_size=float(row.get("best_yes_bid_size", 0.0) or 0.0),
        implied_yes_ask_size=float(row.get("implied_yes_ask_size", 0.0) or 0.0),
        yes_depth_contracts=float(row.get("yes_depth_contracts", 0.0) or 0.0),
        no_depth_contracts=float(row.get("no_depth_contracts", 0.0) or 0.0),
        execution_notes=str(row.get("execution_notes", "") or ""),
        profit_taking_strategy=str(row.get("profit_taking_strategy", "") or ""),
    )


def main() -> int:
    args = build_parser().parse_args()
    engine = KalshiResearchEngine()
    memory_path = settings.observe_near_miss_family_memory_file
    atomic_write_json(str(memory_path), {"updated_at": "", "families": {}})

    near_rows = load_rows(settings.observe_near_miss_log_file, args.limit)
    run_rows = load_rows(settings.observe_log_file, args.limit)

    near_batches = 0
    near_items = 0
    for row in near_rows:
        near_misses = [miss for miss in (row.get("near_misses") or []) if isinstance(miss, dict)]
        if not near_misses:
            continue
        engine._update_observe_near_miss_family_memory(near_misses)
        near_batches += 1
        near_items += len(near_misses)

    accepted_batches = 0
    accepted_items = 0
    for row in run_rows:
        candidates: list[ResearchCandidate] = []
        for bucket in (
            "top_tradeable_candidates",
            "top_quoted_blocked_candidates",
            "top_watchlist_candidates",
            "top_candidates",
        ):
            for item in row.get(bucket) or []:
                if not isinstance(item, dict):
                    continue
                candidate = candidate_from_row(item)
                if candidate is not None:
                    candidates.append(candidate)
        if not candidates:
            continue
        engine._record_observe_family_graduations(candidates)
        accepted_batches += 1
        accepted_items += len(candidates)

    print("Rebuilt observe near-miss family memory")
    print(f"Output: {memory_path}")
    print(f"Near-miss batches: {near_batches}")
    print(f"Near-miss items: {near_items}")
    print(f"Accepted batches: {accepted_batches}")
    print(f"Accepted items: {accepted_items}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
