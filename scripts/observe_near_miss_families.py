#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from kalshi_bot.config import settings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Summarize near-miss quality by event family.")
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
    recent: list[dict] = []
    for row in rows:
        recorded_at = parse_dt(str(row.get("recorded_at") or ""))
        if recorded_at is None or recorded_at < cutoff:
            continue
        item = dict(row)
        item["_recorded_at_dt"] = recorded_at
        recent.append(item)
    return recent


def event_key_for_ticker(ticker: str) -> str:
    clean = str(ticker or "").strip()
    if "-" in clean:
        return clean.rsplit("-", 1)[0]
    return clean


def collect_family_stats(rows: list[dict]) -> dict[str, dict]:
    families: dict[str, dict] = {}
    for row in rows:
        for miss in row.get("near_misses") or []:
            if not isinstance(miss, dict):
                continue
            ticker = str(miss.get("ticker") or "").strip()
            if not ticker:
                continue
            family = event_key_for_ticker(ticker)
            entry = families.setdefault(
                family,
                {
                    "count": 0,
                    "tickers": set(),
                    "best_ask": 99.0,
                    "best_spread": 99.0,
                    "best_volume": 0.0,
                    "latest": miss,
                    "reasons": Counter(),
                },
            )
            entry["count"] += 1
            entry["tickers"].add(ticker)
            entry["best_ask"] = min(float(entry["best_ask"]), float(miss.get("yes_ask", 99.0) or 99.0))
            entry["best_spread"] = min(float(entry["best_spread"]), float(miss.get("spread", 99.0) or 99.0))
            entry["best_volume"] = max(float(entry["best_volume"]), float(miss.get("volume", 0.0) or 0.0))
            entry["latest"] = miss
            entry["reasons"][str(miss.get("reason") or "unknown")] += 1
    return families


def collect_accepted_families(rows: list[dict]) -> dict[str, int]:
    accepted: Counter[str] = Counter()
    for row in rows:
        for bucket in (
            "top_tradeable_candidates",
            "top_quoted_blocked_candidates",
            "top_watchlist_candidates",
            "top_candidates",
        ):
            for candidate in row.get(bucket) or []:
                if not isinstance(candidate, dict):
                    continue
                ticker = str(candidate.get("market_ticker") or "").strip()
                if not ticker:
                    continue
                accepted[event_key_for_ticker(ticker)] += 1
    return dict(accepted)


def family_priority(entry: dict, accepted_count: int) -> float:
    best_ask = float(entry.get("best_ask", 99.0) or 99.0)
    best_spread = float(entry.get("best_spread", 99.0) or 99.0)
    best_volume = float(entry.get("best_volume", 0.0) or 0.0)
    count = float(entry.get("count", 0) or 0)
    ticker_count = len(entry.get("tickers") or ())
    low_price_bonus = 1.0 if 0.0 < best_ask <= settings.observe_ask_only_max_entry_price else 0.0
    spread_bonus = 1.0 if 0.0 < best_spread <= settings.observe_quoted_blocked_max_spread_shortfall else 0.0
    volume_score = min(1.0, best_volume / max(100.0, settings.research_min_volume * 2.0))
    recurrence_score = min(1.0, count / 4.0)
    breadth_score = min(1.0, ticker_count / 3.0)
    acceptance_score = min(1.0, accepted_count / 2.0)
    return (
        (0.25 * low_price_bonus)
        + (0.20 * spread_bonus)
        + (0.20 * volume_score)
        + (0.15 * recurrence_score)
        + (0.10 * breadth_score)
        + (0.10 * acceptance_score)
    )


def strongest_rows(families: dict[str, dict], accepted: dict[str, int], top: int) -> list[str]:
    ranked: list[tuple[float, str]] = []
    for family, entry in families.items():
        accepted_count = int(accepted.get(family, 0) or 0)
        priority = family_priority(entry, accepted_count)
        latest = entry.get("latest") or {}
        ranked.append(
            (
                priority,
                f"{family} score={priority:.2f} misses={entry['count']} "
                f"tickers={len(entry['tickers'])} accepted={accepted_count} "
                f"best_ask={float(entry['best_ask']):.3f} "
                f"best_spread={float(entry['best_spread']):.3f} "
                f"best_vol={float(entry['best_volume']):.0f} "
                f"latest={latest.get('ticker','')}",
            )
        )
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [line for _, line in ranked[: max(1, top)]]


def recurring_rows(families: dict[str, dict], accepted: dict[str, int], top: int) -> list[str]:
    ranked = sorted(
        families.items(),
        key=lambda item: (
            -int(item[1].get("count", 0) or 0),
            float(item[1].get("best_ask", 99.0) or 99.0),
            float(item[1].get("best_spread", 99.0) or 99.0),
        ),
    )
    rows: list[str] = []
    for family, entry in ranked[: max(1, top)]:
        rows.append(
            f"{family} misses={entry['count']} tickers={len(entry['tickers'])} "
            f"accepted={int(accepted.get(family, 0) or 0)} "
            f"best_ask={float(entry['best_ask']):.3f} best_spread={float(entry['best_spread']):.3f}"
        )
    return rows


def graduation_rows(families: dict[str, dict], accepted: dict[str, int], top: int) -> list[str]:
    ranked = sorted(
        ((family, count) for family, count in accepted.items() if family in families),
        key=lambda item: (-item[1], float(families[item[0]].get("best_ask", 99.0) or 99.0)),
    )
    rows: list[str] = []
    for family, count in ranked[: max(1, top)]:
        entry = families[family]
        rows.append(
            f"{family} accepted={count} misses={entry['count']} "
            f"best_ask={float(entry['best_ask']):.3f} best_spread={float(entry['best_spread']):.3f}"
        )
    return rows


def blocker_mix_rows(families: dict[str, dict], top: int) -> list[str]:
    ranked = sorted(
        families.items(),
        key=lambda item: (-int(item[1].get("count", 0) or 0), item[0]),
    )
    rows: list[str] = []
    for family, entry in ranked[: max(1, top)]:
        reasons = entry.get("reasons") or Counter()
        top_reasons = ", ".join(
            f"{reason}={count}"
            for reason, count in reasons.most_common(3)
        )
        rows.append(f"{family} {top_reasons or 'none'}")
    return rows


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

    families = collect_family_stats(near_rows)
    accepted = collect_accepted_families(run_rows)

    print("Observe near-miss families")
    print(f"Near-miss source: {settings.observe_near_miss_log_file}")
    print(f"Observe-run source: {settings.observe_log_file}")
    print(f"Window: last {args.minutes}m")
    print(f"Families: {len(families)}")
    print()
    print_section("Strongest families", strongest_rows(families, accepted, args.top))
    print()
    print_section("Recurring families", recurring_rows(families, accepted, args.top))
    print()
    print_section("Graduated families", graduation_rows(families, accepted, args.top))
    print()
    print_section("Blocker mix", blocker_mix_rows(families, args.top))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
