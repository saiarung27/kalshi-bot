#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path

from kalshi_bot.config import settings
from kalshi_bot.live_assist import execution_history_gate
from kalshi_bot.observe_memory import ObserveLiquidityMemory, summarize_memory_entry


MEMORY = ObserveLiquidityMemory()


def candidate_memory_snapshot(candidate: dict | None) -> tuple[dict, dict]:
    if not candidate:
        return {}, {}
    ticker = str(candidate.get("market_ticker", "") or "")
    side = str(candidate.get("trade_side", "") or "").lower() or None
    event_key = MEMORY.event_key_for_ticker(ticker)
    market_memory = summarize_memory_entry(MEMORY.get_market_entry(ticker, side=side))
    event_memory = summarize_memory_entry(MEMORY.get_event_entry(event_key, side=side))
    return market_memory, event_memory


def candidate_rank(candidate: dict | None) -> tuple[float, ...]:
    if not candidate:
        return (0.0, 0.0, 0.0, 0.0)
    market_memory, event_memory = candidate_memory_snapshot(candidate)
    trust_bonus = 0.0
    if event_memory.get("trust_label") == "trusted":
        trust_bonus = 0.05
    elif event_memory.get("trust_label") == "avoid":
        trust_bonus = -0.05
    return (
        float(bool(candidate.get("executable"))),
        float(candidate.get("execution_quality_score", 0.0) or 0.0) + trust_bonus,
        float(candidate.get("edge_bps", 0.0) or 0.0) + (float(event_memory.get("effective_score", 0.0) or 0.0) * 100.0),
        float(candidate.get("confidence", 0.0) or 0.0) + (float(market_memory.get("effective_score", 0.0) or 0.0) * 0.25),
    )


def load_recent_rows(path: Path, limit: int) -> list[dict]:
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
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    return rows[-limit:]


def load_alert_rows(path: Path, limit: int) -> list[dict]:
    return load_recent_rows(path, limit)


def parse_recorded_at(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def filter_rows_by_minutes(rows: list[dict], minutes: int) -> list[dict]:
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    filtered: list[dict] = []
    for row in rows:
        recorded_at = parse_recorded_at(str(row.get("recorded_at") or ""))
        if recorded_at is None:
            continue
        if recorded_at >= cutoff:
            filtered.append(row)
    return filtered


def format_candidate(candidate: dict | None) -> str:
    if not candidate:
        return "none"
    market_memory, event_memory = candidate_memory_snapshot(candidate)
    return (
        f"{candidate.get('market_ticker', '')} "
        f"side={str(candidate.get('trade_side', 'yes')).upper()} "
        f"edge={candidate.get('edge_bps', 0):+.0f}bps "
        f"conf={candidate.get('confidence', 0):.2f} "
        f"exec={'yes' if candidate.get('executable') else 'no'} "
        f"xq={candidate.get('execution_quality_score', 0):.2f} "
        f"entry={candidate.get('entry_price', 0):.3f} "
        f"side_p={candidate.get('side_probability', 0):.3f} "
        f"mem={event_memory.get('trust_label', 'neutral')} "
        f"f_mem={event_memory.get('tradable_family_score', 0):.2f} "
        f"e_mem={event_memory.get('effective_score', 0):.2f} "
        f"m_mem={market_memory.get('effective_score', 0):.2f}"
    )


def format_alert_candidate(candidate: dict | None) -> str:
    if not candidate:
        return "none"
    _, event_memory = candidate_memory_snapshot(candidate)
    return (
        f"{candidate.get('market_ticker', '')} "
        f"side={str(candidate.get('trade_side', 'yes')).upper()} "
        f"edge={candidate.get('edge_bps', 0):+.0f}bps "
        f"conf={candidate.get('confidence', 0):.2f} "
        f"exec={'yes' if candidate.get('executable') else 'no'} "
        f"xq={candidate.get('execution_quality_score', 0):.2f} "
        f"entry={candidate.get('entry_price', 0):.3f} "
        f"mem={event_memory.get('trust_label', 'neutral')} "
        f"f_mem={event_memory.get('tradable_family_score', 0):.2f}"
    )


def format_age(ts: datetime | None) -> str:
    if ts is None:
        return "unknown"
    seconds = max(0, int((datetime.now(timezone.utc) - ts).total_seconds()))
    if seconds < 60:
        return f"{seconds}s ago"
    minutes, rem = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {rem}s ago"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m ago"


def newest_opportunities(rows: list[dict], limit: int) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for row in reversed(rows):
        for candidate in row.get("new_candidates", []):
            ticker = str(candidate.get("market_ticker") or "")
            if not ticker or ticker in seen:
                continue
            seen.add(ticker)
            result.append(format_candidate(candidate))
            if len(result) >= limit:
                return result
    return result


def top_movers(rows: list[dict], key: str, limit: int, reverse: bool) -> list[str]:
    items: list[tuple[float, dict]] = []
    for row in rows:
        for entry in row.get(key, []):
            try:
                score = float(entry.get("delta_score", 0.0))
            except (TypeError, ValueError):
                score = 0.0
            candidate = entry.get("candidate") or {}
            items.append((score, candidate))
    items.sort(key=lambda item: item[0], reverse=reverse)
    return [
        f"{format_candidate(candidate)} delta={score:+.1f}"
        for score, candidate in items[:limit]
    ]


def persistent_names(rows: list[dict], limit: int) -> list[str]:
    counter: Counter[str] = Counter()
    latest: dict[str, dict] = {}
    for row in rows:
        for bucket in ("new_candidates",):
            for candidate in row.get(bucket, []):
                ticker = str(candidate.get("market_ticker") or "")
                if not ticker:
                    continue
                counter[ticker] += 1
                latest[ticker] = candidate
        for bucket in ("improving_candidates", "deteriorating_candidates"):
            for entry in row.get(bucket, []):
                candidate = entry.get("candidate") or {}
                ticker = str(candidate.get("market_ticker") or "")
                if not ticker:
                    continue
                counter[ticker] += 1
                latest[ticker] = candidate
    result: list[str] = []
    for ticker, count in counter.most_common(limit):
        result.append(f"{format_candidate(latest.get(ticker))} appearances={count}")
    return result


def readiness_mix(rows: list[dict]) -> list[str]:
    known = 0
    suppressed = 0
    reconcile_mismatch_total = 0
    blocker_counts: Counter[str] = Counter()
    for row in rows:
        readiness = row.get("live_readiness") or {}
        if not readiness:
            continue
        if bool(readiness.get("known")):
            known += 1
        if bool(readiness.get("queue_suppressed")):
            suppressed += 1
        reconcile_mismatch_total += int(readiness.get("reconcile_mismatch_count") or 0)
        for blocker in readiness.get("blockers") or []:
            blocker_counts[str(blocker)] += 1
    if known <= 0:
        return ["no readiness annotations in recent observe rows"]
    lines = [
        f"readiness_known_cycles={known}",
        f"queue_suppressed_cycles={suppressed} ({(100.0 * suppressed / max(1, known)):.0f}%)",
        f"avg_reconcile_mismatches_per_cycle={reconcile_mismatch_total / max(1, known):.2f}",
    ]
    if blocker_counts:
        blocker, count = blocker_counts.most_common(1)[0]
        lines.append(f"top_readiness_blocker={blocker} hits={count}")
    return lines


def strongest_current(rows: list[dict], field: str) -> dict | None:
    candidates = [row.get(field) for row in rows if row.get(field)]
    if not candidates:
        return None
    if field == "strongest_edge":
        return max(candidates, key=candidate_rank)
    return max(candidates, key=lambda item: (float(item.get("confidence", 0.0) or 0.0), candidate_rank(item)))


def trend_scores(rows: list[dict], limit: int) -> list[str]:
    scores: dict[str, float] = {}
    appearances: Counter[str] = Counter()
    latest: dict[str, dict] = {}

    for row in rows:
        for candidate in row.get("new_candidates", []):
            ticker = str(candidate.get("market_ticker") or "")
            if not ticker:
                continue
            scores[ticker] = scores.get(ticker, 0.0) + 8.0
            appearances[ticker] += 1
            latest[ticker] = candidate

        for candidate in row.get("dropped_candidates", []):
            ticker = str(candidate.get("market_ticker") or "")
            if not ticker:
                continue
            scores[ticker] = scores.get(ticker, 0.0) - 6.0
            latest[ticker] = candidate

        for bucket, weight in (("improving_candidates", 1.0), ("deteriorating_candidates", 1.0)):
            for entry in row.get(bucket, []):
                candidate = entry.get("candidate") or {}
                ticker = str(candidate.get("market_ticker") or "")
                if not ticker:
                    continue
                try:
                    delta_score = float(entry.get("delta_score", 0.0))
                except (TypeError, ValueError):
                    delta_score = 0.0
                scores[ticker] = scores.get(ticker, 0.0) + (delta_score * weight)
                appearances[ticker] += 1
                latest[ticker] = candidate

        for field in ("strongest_edge", "strongest_confidence"):
            candidate = row.get(field) or {}
            ticker = str(candidate.get("market_ticker") or "")
            if not ticker:
                continue
            edge = float(candidate.get("edge_bps", 0.0) or 0.0)
            conf = float(candidate.get("confidence", 0.0) or 0.0)
            scores[ticker] = scores.get(ticker, 0.0) + (edge / 25.0) + (conf * 10.0)
            latest[ticker] = candidate

    ranked = sorted(
        scores.items(),
        key=lambda item: (
            item[1],
            candidate_rank(latest.get(item[0]) or {}),
            appearances[item[0]],
        ),
        reverse=True,
    )
    lines: list[str] = []
    for ticker, score in ranked[:limit]:
        candidate = latest.get(ticker) or {}
        lines.append(
            f"{format_candidate(candidate)} trend={score:+.1f} appearances={appearances[ticker]}"
        )
    return lines


def latest_alerts(rows: list[dict], limit: int) -> list[str]:
    lines: list[str] = []
    for row in reversed(rows[-limit:]):
        candidate = row.get("candidate") or {}
        reasons = ",".join(row.get("reasons", []))
        recorded_at = parse_recorded_at(str(row.get("recorded_at") or ""))
        lines.append(
            f"{format_alert_candidate(candidate)} reasons={reasons} "
            f"trend={float(row.get('trend_score', 0.0)):.1f} seen={format_age(recorded_at)}"
        )
    return lines


def frequent_alert_tickers(rows: list[dict], limit: int) -> list[str]:
    counter: Counter[str] = Counter()
    latest: dict[str, dict] = {}
    for row in rows:
        candidate = row.get("candidate") or {}
        ticker = str(row.get("ticker") or candidate.get("market_ticker") or "")
        if not ticker:
            continue
        counter[ticker] += 1
        latest[ticker] = candidate
    return [
        f"{format_alert_candidate(latest.get(ticker))} alerts={count}"
        for ticker, count in counter.most_common(limit)
    ]


def alert_reason_counts(rows: list[dict], limit: int) -> list[str]:
    counter: Counter[str] = Counter()
    for row in rows:
        for reason in row.get("reasons", []):
            counter[str(reason)] += 1
    return [f"{reason} count={count}" for reason, count in counter.most_common(limit)]


def high_conviction_candidates(rows: list[dict], limit: int) -> list[str]:
    ranked: dict[str, dict] = {}
    for row in rows:
        for field in ("strongest_edge", "strongest_confidence"):
            candidate = row.get(field) or {}
            ticker = str(candidate.get("market_ticker") or "")
            if not ticker:
                continue
            edge = float(candidate.get("edge_bps", 0.0) or 0.0)
            conf = float(candidate.get("confidence", 0.0) or 0.0)
            executable = bool(candidate.get("executable"))
            if edge < settings.observe_alert_min_edge_bps and conf < settings.observe_alert_min_confidence:
                continue
            if not executable:
                continue
            history = execution_history_gate(candidate, memory=MEMORY)
            if not history.get("eligible"):
                continue
            existing = ranked.get(ticker)
            score = edge + (conf * 100.0) + (float(candidate.get("execution_quality_score", 0.0) or 0.0) * 100.0)
            payload = {"candidate": candidate, "score": score}
            if existing is None or score > existing["score"]:
                ranked[ticker] = payload

        for bucket in ("new_candidates",):
            for candidate in row.get(bucket, []):
                ticker = str(candidate.get("market_ticker") or "")
                if not ticker:
                    continue
                edge = float(candidate.get("edge_bps", 0.0) or 0.0)
                conf = float(candidate.get("confidence", 0.0) or 0.0)
                executable = bool(candidate.get("executable"))
                if edge < settings.observe_alert_min_edge_bps and conf < settings.observe_alert_min_confidence:
                    continue
                if not executable:
                    continue
                history = execution_history_gate(candidate, memory=MEMORY)
                if not history.get("eligible"):
                    continue
                score = edge + (conf * 100.0) + (float(candidate.get("execution_quality_score", 0.0) or 0.0) * 100.0)
                existing = ranked.get(ticker)
                payload = {"candidate": candidate, "score": score}
                if existing is None or score > existing["score"]:
                    ranked[ticker] = payload

    ordered = sorted(ranked.values(), key=lambda row: row["score"], reverse=True)
    return [format_candidate(row["candidate"]) for row in ordered[:limit]]


def high_conviction_alerts(rows: list[dict], limit: int) -> list[str]:
    selected: list[str] = []
    seen: set[str] = set()
    for row in reversed(rows):
        candidate = row.get("candidate") or {}
        ticker = str(row.get("ticker") or candidate.get("market_ticker") or "")
        if not ticker or ticker in seen:
            continue
        reasons = set(str(reason) for reason in row.get("reasons", []))
        meets_live_ready = (
            "executable" in reasons
            and (
                f"edge>={settings.observe_alert_min_edge_bps:.0f}bps" in reasons
                or f"conf>={settings.observe_alert_min_confidence:.2f}" in reasons
                or f"trend>={settings.observe_alert_min_trend_score:.1f}" in reasons
            )
        )
        if not meets_live_ready:
            continue
        history = execution_history_gate(candidate, memory=MEMORY)
        if not history.get("eligible"):
            continue
        seen.add(ticker)
        selected.append(
            f"{format_alert_candidate(candidate)} reasons={','.join(row.get('reasons', []))} "
            f"trend={float(row.get('trend_score', 0.0)):.1f}"
        )
        if len(selected) >= limit:
            break
    return selected


def print_section(title: str, lines: list[str]) -> None:
    print(title)
    if lines:
        for line in lines:
            print(f"  {line}")
    else:
        print("  none")


def summarize_rows(rows: list[dict], *, top: int) -> None:
    newest = newest_opportunities(rows, limit=max(1, top))
    improvers = top_movers(rows, key="improving_candidates", limit=max(1, top), reverse=True)
    deteriorators = top_movers(rows, key="deteriorating_candidates", limit=max(1, top), reverse=False)
    persistent = persistent_names(rows, limit=max(1, top))
    trends = trend_scores(rows, limit=max(1, top))
    best_edge = strongest_current(rows, "strongest_edge")
    best_conf = strongest_current(rows, "strongest_confidence")

    print("Strongest current edge")
    print(f"  {format_candidate(best_edge)}")
    print("Strongest current confidence")
    print(f"  {format_candidate(best_conf)}")
    print()
    print_section("Top trend scores", trends)
    print()
    print_section("Newest opportunities", newest)
    print()
    print_section("Biggest improvers", improvers)
    print()
    print_section("Biggest deteriorators", deteriorators)
    print()
    print_section("Most persistent watchlist names", persistent)
    print()
    print_section("Readiness mix", readiness_mix(rows))


def summarize_alert_rows(rows: list[dict], *, top: int) -> None:
    print_section("Latest alerts", latest_alerts(rows, limit=max(1, top)))
    print()
    print_section("Most frequent alerting tickers", frequent_alert_tickers(rows, limit=max(1, top)))
    print()
    print_section("Alerts by reason", alert_reason_counts(rows, limit=max(1, top)))


def summarize_high_conviction(rows: list[dict], alert_rows: list[dict], *, top: int) -> None:
    print(
        "High conviction thresholds"
        f" edge>={settings.observe_alert_min_edge_bps:.0f}bps"
        f" conf>={settings.observe_alert_min_confidence:.2f}"
        f" trend>={settings.observe_alert_min_trend_score:.1f}"
        f" exec_score>={settings.observe_execution_min_score:.2f}"
        f" hist_samples>={settings.live_assist_min_execution_samples}"
        f" hist_score>={settings.live_assist_min_execution_score:.2f}"
        f" family_score>={settings.live_assist_min_tradable_family_score:.2f}"
    )
    print_section("High conviction candidates", high_conviction_candidates(rows, limit=max(1, top)))
    print()
    print_section("High conviction alerts", high_conviction_alerts(alert_rows, limit=max(1, top)))


def main() -> int:
    parser = argparse.ArgumentParser(description="Summarize recent observe delta records.")
    parser.add_argument("--limit", type=int, default=50, help="Number of delta records to inspect")
    parser.add_argument("--top", type=int, default=5, help="Number of rows to print per section")
    parser.add_argument(
        "--windows",
        default="5,15,60",
        help="Comma-separated recent windows in minutes, for example 5,15,60",
    )
    parser.add_argument(
        "--high-conviction-only",
        action="store_true",
        help="Show only names meeting the configured live-ready thresholds",
    )
    args = parser.parse_args()

    rows = load_recent_rows(settings.observe_delta_log_file, limit=max(1, args.limit))
    if not rows:
        print(f"No observe delta data found in {settings.observe_delta_log_file}")
        return 1
    alert_rows = load_alert_rows(settings.observe_alert_log_file, limit=max(1, args.limit))

    windows: list[int] = []
    for piece in str(args.windows).split(","):
        piece = piece.strip()
        if not piece:
            continue
        try:
            value = int(piece)
        except ValueError:
            continue
        if value > 0:
            windows.append(value)
    windows = sorted(set(windows))

    print(f"Observe delta summary from {len(rows)} records")
    print(f"Source: {settings.observe_delta_log_file}")
    print()

    if args.high_conviction_only:
        print("High conviction only")
        summarize_high_conviction(rows, alert_rows, top=args.top)
        for minutes in windows:
            window_rows = filter_rows_by_minutes(rows, minutes)
            window_alert_rows = filter_rows_by_minutes(alert_rows, minutes) if alert_rows else []
            print()
            print(f"Last {minutes}m")
            print(f"  records={len(window_rows)} alert_records={len(window_alert_rows)}")
            summarize_high_conviction(window_rows, window_alert_rows, top=args.top)
        return 0

    print("All loaded records")
    summarize_rows(rows, top=args.top)
    if alert_rows:
        print()
        print("Recent alerts")
        summarize_alert_rows(alert_rows, top=args.top)

    for minutes in windows:
        window_rows = filter_rows_by_minutes(rows, minutes)
        window_alert_rows = filter_rows_by_minutes(alert_rows, minutes) if alert_rows else []
        print()
        print(f"Last {minutes}m")
        print(f"  records={len(window_rows)}")
        summarize_rows(window_rows, top=args.top)
        if window_alert_rows:
            print()
            print(f"  alert_records={len(window_alert_rows)}")
            summarize_alert_rows(window_alert_rows, top=args.top)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
