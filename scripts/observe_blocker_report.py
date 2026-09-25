#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from kalshi_bot.config import settings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Summarize rolling observe blocker patterns.")
    parser.add_argument("--limit", type=int, default=500, help="Max recent blocker records to load")
    parser.add_argument("--top", type=int, default=6, help="Rows to show per section")
    parser.add_argument(
        "--windows",
        type=str,
        default="15,60,240",
        help="Comma-separated rolling windows in minutes",
    )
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


def parse_minutes(text: str) -> list[int]:
    minutes: list[int] = []
    for chunk in text.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            value = int(chunk)
        except ValueError:
            continue
        if value > 0:
            minutes.append(value)
    return minutes or [60]


def parse_dt(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def filter_recent(rows: list[dict], minutes: int) -> list[dict]:
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    filtered: list[dict] = []
    for row in rows:
        recorded_at = parse_dt(str(row.get("recorded_at") or ""))
        if recorded_at is None:
            continue
        if recorded_at >= cutoff:
            filtered.append(row)
    return filtered


def blocker_counter(rows: list[dict]) -> Counter[str]:
    counter: Counter[str] = Counter()
    for row in rows:
        blockers = row.get("quoted_blocked_blockers") or {}
        if not isinstance(blockers, dict):
            continue
        for name, count in blockers.items():
            try:
                counter[str(name)] += int(count)
            except (TypeError, ValueError):
                continue
    return counter


def reason_counter(rows: list[dict]) -> Counter[str]:
    counter: Counter[str] = Counter()
    for row in rows:
        reasons = row.get("screen_reason_counts") or {}
        if not isinstance(reasons, dict):
            continue
        for name, count in reasons.items():
            try:
                counter[str(name)] += int(count)
            except (TypeError, ValueError):
                continue
    return counter


def aggregate_counts(rows: list[dict]) -> dict[str, float]:
    total_cycles = len(rows)
    quoted_cycles = sum(1 for row in rows if int(row.get("quoted_blocked_count", 0) or 0) > 0)
    sane_cycles = sum(1 for row in rows if int(row.get("sane_quoted_blocked_count", 0) or 0) > 0)
    quoted_total = sum(int(row.get("quoted_blocked_count", 0) or 0) for row in rows)
    sane_total = sum(int(row.get("sane_quoted_blocked_count", 0) or 0) for row in rows)
    tradeable_total = sum(int(row.get("tradeable_count", 0) or 0) for row in rows)
    ask_only_total = sum(int(row.get("ask_only_watchlist_count", 0) or 0) for row in rows)
    quoted_total_markets = sum(int(row.get("quoted_count", 0) or 0) for row in rows)
    scanned_total = sum(int(row.get("scanned_count", 0) or 0) for row in rows)
    blocker_totals = blocker_counter(rows)
    blocker_sum = sum(blocker_totals.values())
    dominant_name = blocker_totals.most_common(1)[0][0] if blocker_totals else "none"
    return {
        "cycles": float(total_cycles),
        "quoted_cycles": float(quoted_cycles),
        "sane_cycles": float(sane_cycles),
        "quoted_total": float(quoted_total),
        "sane_total": float(sane_total),
        "tradeable_total": float(tradeable_total),
        "ask_only_total": float(ask_only_total),
        "quoted_total_markets": float(quoted_total_markets),
        "scanned_total": float(scanned_total),
        "blocker_sum": float(blocker_sum),
        "dominant_name": 0.0,
        "dominant_label": dominant_name,
    }


def pct(numerator: float, denominator: float) -> float:
    if denominator <= 0:
        return 0.0
    return 100.0 * numerator / denominator


def format_summary(rows: list[dict]) -> list[str]:
    stats = aggregate_counts(rows)
    cycles = stats["cycles"]
    if cycles <= 0:
        return ["no data"]
    return [
        f"cycles={int(cycles)} quoted_cycles={pct(stats['quoted_cycles'], cycles):.0f}% sane_cycles={pct(stats['sane_cycles'], cycles):.0f}%",
        f"avg_scanned={stats['scanned_total'] / cycles:.1f} avg_quoted={stats['quoted_total_markets'] / cycles:.1f} avg_tradeable={stats['tradeable_total'] / cycles:.2f}",
        f"avg_quoted_blocked={stats['quoted_total'] / cycles:.2f} avg_sane_quoted_blocked={stats['sane_total'] / cycles:.2f} avg_ask_only={stats['ask_only_total'] / cycles:.2f}",
        f"dominant_blocker={stats['dominant_label']}",
    ]


def format_top_blockers(rows: list[dict], top: int) -> list[str]:
    counter = blocker_counter(rows)
    quoted_total = sum(int(row.get("quoted_blocked_count", 0) or 0) for row in rows)
    lines: list[str] = []
    for name, count in counter.most_common(max(1, top)):
        lines.append(
            f"{name} hits={count} per_quoted_blocked={count / max(1, quoted_total):.2f}"
        )
    return lines


def blocker_trend(rows: list[dict], top: int) -> list[str]:
    if len(rows) < 4:
        return []
    midpoint = max(1, len(rows) // 2)
    older = rows[:midpoint]
    newer = rows[midpoint:]
    old_counter = blocker_counter(older)
    new_counter = blocker_counter(newer)
    names = sorted(set(old_counter) | set(new_counter))
    ranked: list[tuple[float, str, int, int]] = []
    for name in names:
        old_hits = old_counter.get(name, 0)
        new_hits = new_counter.get(name, 0)
        delta = float(new_hits - old_hits)
        ranked.append((abs(delta), name, old_hits, new_hits))
    ranked.sort(reverse=True)
    lines: list[str] = []
    for _, name, old_hits, new_hits in ranked[: max(1, top)]:
        change = new_hits - old_hits
        direction = "up" if change > 0 else "down" if change < 0 else "flat"
        lines.append(f"{name} {direction} old={old_hits} new={new_hits} delta={change:+d}")
    return lines


def blocker_mix(rows: list[dict]) -> list[str]:
    stats = aggregate_counts(rows)
    cycles = max(1.0, stats["cycles"])
    quoted_avg = stats["quoted_total"] / cycles
    ask_avg = stats["ask_only_total"] / cycles
    tradeable_avg = stats["tradeable_total"] / cycles
    lines = [
        f"ask_only_share_vs_quoted={ask_avg / max(0.01, quoted_avg):.2f}x",
        f"tradeable_per_cycle={tradeable_avg:.2f}",
        f"sane_quoted_blocked_per_cycle={stats['sane_total'] / cycles:.2f}",
    ]
    if ask_avg > max(0.5, quoted_avg * 1.25):
        lines.append("venue_mode=ask_only_dominant")
    elif quoted_avg > max(0.5, ask_avg):
        lines.append("venue_mode=quoted_but_blocked")
    else:
        lines.append("venue_mode=mixed")
    return lines


def quality_bar_mix(rows: list[dict], top: int) -> list[str]:
    counter = reason_counter(rows)
    lines: list[str] = []
    for name in (
        "quoted_blocked_below_quality_bar",
        "ask_only_below_quality_bar",
        "accepted_yes_quoted_blocked",
        "accepted_no_quoted_blocked",
        "accepted_yes_watchlist",
    ):
        if counter.get(name, 0) > 0:
            lines.append(f"{name}={counter[name]}")
    if lines:
        return lines[: max(1, top)]
    for name, count in counter.most_common(max(1, top)):
        lines.append(f"{name}={count}")
    return lines


def readiness_suppression(rows: list[dict], top: int) -> list[str]:
    known = 0
    suppressed = 0
    blocker_counts: Counter[str] = Counter()
    for row in rows:
        readiness = row.get("live_readiness") or {}
        if not readiness:
            continue
        if bool(readiness.get("known")):
            known += 1
        if bool(readiness.get("queue_suppressed")):
            suppressed += 1
        for blocker in readiness.get("blockers") or []:
            blocker_counts[str(blocker)] += 1
    if known <= 0:
        return ["no readiness annotations in blocker rows"]
    lines = [
        f"readiness_known_cycles={known}",
        f"queue_suppressed_cycles={suppressed} ({pct(suppressed, known):.0f}%)",
    ]
    for name, count in blocker_counts.most_common(max(1, top)):
        lines.append(f"{name} hits={count}")
    return lines


def print_section(title: str, rows: list[str]) -> None:
    print(title)
    if not rows:
        print("  none")
        return
    for row in rows:
        print(f"  {row}")


def main() -> int:
    args = build_parser().parse_args()
    rows = load_rows(settings.observe_blocker_log_file, args.limit)
    if not rows:
        print(f"No observe blocker data found in {settings.observe_blocker_log_file}")
        return 1

    windows = parse_minutes(args.windows)
    print("Observe blocker report")
    print(f"Source: {settings.observe_blocker_log_file}")
    print(f"Loaded rows: {len(rows)}")

    for minutes in windows:
        window_rows = filter_recent(rows, minutes)
        print()
        print(f"Window: last {minutes}m")
        if not window_rows:
            print("  no data")
            continue
        print_section("Summary", format_summary(window_rows))
        print()
        print_section("Top blockers", format_top_blockers(window_rows, args.top))
        print()
        print_section("Blocker trend", blocker_trend(window_rows, args.top))
        print()
        print_section("Venue mix", blocker_mix(window_rows))
        print()
        print_section("Quality-bar mix", quality_bar_mix(window_rows, args.top))
        print()
        print_section("Readiness suppression", readiness_suppression(window_rows, args.top))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
