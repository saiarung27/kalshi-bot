#!/usr/bin/env python3
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path

from kalshi_bot.config import settings
from kalshi_bot.utils.persistence import load_json_file


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Break down near-miss family history by observation depth and momentum.")
    parser.add_argument("--top", type=int, default=10, help="Rows to show per section")
    return parser


def load_payload(path: Path) -> dict:
    payload = load_json_file(str(path), default={"updated_at": "", "families": {}})
    if not isinstance(payload, dict):
        return {"updated_at": "", "families": {}}
    payload.setdefault("families", {})
    return payload


def parse_dt(value: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def recent_momentum(entry: dict) -> float:
    momentum = float(entry.get("momentum_score", 0.0) or 0.0)
    updated_at = parse_dt(str(entry.get("updated_at") or ""))
    if updated_at is None:
        return momentum
    age_hours = max(0.0, (datetime.now(timezone.utc) - updated_at).total_seconds() / 3600.0)
    decay = max(0.20, 1.0 - min(0.80, age_hours / 24.0))
    return max(-1.0, min(1.0, momentum * decay))


def family_line(family: str, entry: dict) -> str:
    return (
        f"{family} misses={int(entry.get('misses', 0) or 0)} "
        f"quality={float(entry.get('quality_score', 0.0) or 0.0):.2f} "
        f"mom={recent_momentum(entry):+.2f} "
        f"grad={float(entry.get('graduation_score', 0.0) or 0.0):.2f} "
        f"best_ask={float(entry.get('best_ask', 0.0) or 0.0):.3f} "
        f"best_spread={float(entry.get('best_spread', 0.0) or 0.0):.3f}"
    )


def rows_for_single_observation(families: dict[str, dict], top: int) -> list[str]:
    ranked = sorted(
        (
            (family, entry)
            for family, entry in families.items()
            if int(entry.get("misses", 0) or 0) == 1
        ),
        key=lambda item: (
            -float(item[1].get("quality_score", 0.0) or 0.0),
            -float(item[1].get("graduation_score", 0.0) or 0.0),
        ),
    )
    return [family_line(family, entry) for family, entry in ranked[: max(1, top)]]


def rows_for_multi_improving(families: dict[str, dict], top: int) -> list[str]:
    ranked = sorted(
        (
            (family, entry)
            for family, entry in families.items()
            if int(entry.get("misses", 0) or 0) >= 2 and recent_momentum(entry) > 0
        ),
        key=lambda item: (
            -recent_momentum(item[1]),
            -float(item[1].get("quality_score", 0.0) or 0.0),
        ),
    )
    return [family_line(family, entry) for family, entry in ranked[: max(1, top)]]


def rows_for_multi_fading(families: dict[str, dict], top: int) -> list[str]:
    ranked = sorted(
        (
            (family, entry)
            for family, entry in families.items()
            if int(entry.get("misses", 0) or 0) >= 2 and recent_momentum(entry) < 0
        ),
        key=lambda item: (
            recent_momentum(item[1]),
            -float(item[1].get("quality_score", 0.0) or 0.0),
        ),
    )
    return [family_line(family, entry) for family, entry in ranked[: max(1, top)]]


def rows_for_multi_flat(families: dict[str, dict], top: int) -> list[str]:
    ranked = sorted(
        (
            (family, entry)
            for family, entry in families.items()
            if int(entry.get("misses", 0) or 0) >= 2 and abs(recent_momentum(entry)) < 0.01
        ),
        key=lambda item: (
            -float(item[1].get("quality_score", 0.0) or 0.0),
            -float(item[1].get("graduation_score", 0.0) or 0.0),
        ),
    )
    return [family_line(family, entry) for family, entry in ranked[: max(1, top)]]


def print_section(title: str, rows: list[str]) -> None:
    print(title)
    if not rows:
        print("  none")
        return
    for row in rows:
        print(f"  {row}")


def main() -> int:
    args = build_parser().parse_args()
    path = settings.observe_near_miss_family_memory_file
    if not path.exists():
        print(f"No near-miss family memory found at {path}")
        return 1

    payload = load_payload(path)
    families = payload.get("families") or {}
    single_count = sum(1 for entry in families.values() if int(entry.get("misses", 0) or 0) == 1)
    multi_count = sum(1 for entry in families.values() if int(entry.get("misses", 0) or 0) >= 2)

    print("Observe near-miss family history")
    print(f"Source: {path}")
    print(f"Updated: {payload.get('updated_at') or 'unknown'}")
    print(f"Families: {len(families)}")
    print(f"Single-observation families: {single_count}")
    print(f"Multi-observation families: {multi_count}")
    print()
    print_section("Single-observation leaders", rows_for_single_observation(families, args.top))
    print()
    print_section("Multi-observation improving", rows_for_multi_improving(families, args.top))
    print()
    print_section("Multi-observation fading", rows_for_multi_fading(families, args.top))
    print()
    print_section("Multi-observation flat", rows_for_multi_flat(families, args.top))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
