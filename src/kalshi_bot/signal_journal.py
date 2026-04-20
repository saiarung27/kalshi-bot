from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from kalshi_bot.config import settings
from kalshi_bot.utils.persistence import append_jsonl


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def build_signal_id(*parts: Any) -> str:
    basis = "|".join(str(part or "") for part in parts)
    digest = hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]
    return f"sig-{digest}"


def record_signal_event(
    *,
    stage: str,
    ticker: str,
    signal_id: str,
    candidate: dict | None = None,
    signal_context: dict | None = None,
    market_summary: dict | None = None,
    orderbook_summary: dict | None = None,
    risk_summary: dict | None = None,
    readiness_summary: dict | None = None,
    order_request: dict | None = None,
    order_payload: dict | None = None,
    submit_response: dict | None = None,
    sync_summary: dict | None = None,
    notes: str = "",
) -> None:
    append_jsonl(
        str(settings.signal_journal_file),
        {
            "recorded_at": utc_now_iso(),
            "stage": stage,
            "ticker": ticker,
            "signal_id": signal_id,
            "candidate": candidate or {},
            "signal_context": signal_context or {},
            "market_summary": market_summary or {},
            "orderbook_summary": orderbook_summary or {},
            "risk_summary": risk_summary or {},
            "readiness_summary": readiness_summary or {},
            "order_request": order_request or {},
            "order_payload": order_payload or {},
            "submit_response": submit_response or {},
            "sync_summary": sync_summary or {},
            "notes": notes,
        },
    )


def load_recent_signal_entries(limit: int = 50) -> list[dict]:
    path = settings.signal_journal_file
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


def find_recent_signal_for_ticker(ticker: str, *, minutes: int = 180) -> dict | None:
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    for row in reversed(load_recent_signal_entries(limit=500)):
        if str(row.get("ticker") or "") != ticker:
            continue
        try:
            recorded_at = datetime.fromisoformat(str(row.get("recorded_at") or ""))
        except ValueError:
            continue
        if recorded_at >= cutoff:
            return row
    return None
