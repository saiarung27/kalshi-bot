#!/usr/bin/env python3
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path

from kalshi_bot.config import settings
from kalshi_bot.utils.persistence import load_json_file


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Review durable near-miss family memory.")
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


def strongest_rows(families: dict[str, dict], top: int) -> list[str]:
    ranked = sorted(
        families.items(),
        key=lambda item: (
            -float(item[1].get("quality_score", 0.0) or 0.0),
            -recent_momentum(item[1]),
            -float(item[1].get("graduation_score", 0.0) or 0.0),
            -int(item[1].get("misses", 0) or 0),
        ),
    )
    return [
        (
            f"{family} quality={float(entry.get('quality_score', 0.0) or 0.0):.2f} "
            f"mom={recent_momentum(entry):+.2f} "
            f"grad={float(entry.get('graduation_score', 0.0) or 0.0):.2f} "
            f"misses={int(entry.get('misses', 0) or 0)} "
            f"graduations={int(entry.get('graduations', 0) or 0)} "
            f"best_ask={float(entry.get('best_ask', 0.0) or 0.0):.3f} "
            f"best_spread={float(entry.get('best_spread', 0.0) or 0.0):.3f}"
        )
        for family, entry in ranked[: max(1, top)]
    ]


def stalled_rows(families: dict[str, dict], top: int) -> list[str]:
    ranked = sorted(
        (
            (family, entry)
            for family, entry in families.items()
            if int(entry.get("misses", 0) or 0) >= 2 and int(entry.get("graduations", 0) or 0) == 0
        ),
        key=lambda item: (
            -int(item[1].get("misses", 0) or 0),
            float(item[1].get("best_ask", 99.0) or 99.0),
        ),
    )
    return [
        (
            f"{family} misses={int(entry.get('misses', 0) or 0)} "
            f"quality={float(entry.get('quality_score', 0.0) or 0.0):.2f} "
            f"mom={recent_momentum(entry):+.2f} "
            f"best_ask={float(entry.get('best_ask', 0.0) or 0.0):.3f} "
            f"best_spread={float(entry.get('best_spread', 0.0) or 0.0):.3f}"
        )
        for family, entry in ranked[: max(1, top)]
    ]


def momentum_rows(families: dict[str, dict], top: int, *, direction: str) -> list[str]:
    multiplier = 1.0 if direction == "up" else -1.0
    ranked = sorted(
        (
            (family, entry)
            for family, entry in families.items()
            if multiplier * recent_momentum(entry) > 0
        ),
        key=lambda item: multiplier * recent_momentum(item[1]),
        reverse=True,
    )
    return [
        (
            f"{family} mom={recent_momentum(entry):+.2f} "
            f"quality={float(entry.get('quality_score', 0.0) or 0.0):.2f} "
            f"misses={int(entry.get('misses', 0) or 0)} "
            f"best_ask={float(entry.get('best_ask', 0.0) or 0.0):.3f}"
        )
        for family, entry in ranked[: max(1, top)]
    ]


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
    print("Observe near-miss family memory")
    print(f"Source: {path}")
    print(f"Updated: {payload.get('updated_at') or 'unknown'}")
    print(f"Families: {len(families)}")
    print()
    print_section("Strongest remembered families", strongest_rows(families, args.top))
    print()
    print_section("Improving families", momentum_rows(families, args.top, direction="up"))
    print()
    print_section("Fading families", momentum_rows(families, args.top, direction="down"))
    print()
    print_section("Stalled families", stalled_rows(families, args.top))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
