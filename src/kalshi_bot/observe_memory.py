from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from kalshi_bot.config import settings
from kalshi_bot.utils.persistence import atomic_write_json, load_json_file


class ObserveLiquidityMemory:
    def __init__(self) -> None:
        self.path = str(settings.observe_liquidity_memory_file)
        self.payload = load_json_file(
            self.path,
            default={"updated_at": "", "events": {}, "markets": {}},
        ) or {"updated_at": "", "events": {}, "markets": {}}
        self.payload.setdefault("events", {})
        self.payload.setdefault("markets", {})

    def score(self, *, market_ticker: str, event_key: str, side: str | None = None) -> float:
        market_score = self._entry_score(self.get_market_entry(market_ticker, side=side))
        event_score = self._entry_score(self.get_event_entry(event_key, side=side))
        return (
            market_score * settings.observe_liquidity_memory_market_weight
            + event_score * settings.observe_liquidity_memory_event_weight
        )

    def event_key_for_ticker(self, ticker: str) -> str:
        clean = str(ticker or "").strip()
        if "-" in clean:
            return clean.rsplit("-", 1)[0]
        return clean

    def get_market_entry(self, market_ticker: str, *, side: str | None = None) -> dict[str, Any]:
        entry = self.payload["markets"].get(market_ticker) or {}
        return self._side_entry(entry, side=side)

    def get_event_entry(self, event_key: str, *, side: str | None = None) -> dict[str, Any]:
        entry = self.payload["events"].get(event_key) or {}
        return self._side_entry(entry, side=side)

    def record(
        self,
        *,
        market_ticker: str,
        event_key: str,
        score: float,
        tradeable: bool,
        side: str | None = None,
    ) -> None:
        normalized = max(0.0, min(1.0, float(score)))
        self.payload["markets"][market_ticker] = self._updated_entry(
            self.payload["markets"].get(market_ticker) or {},
            normalized,
            tradeable,
            side=side,
        )
        self.payload["events"][event_key] = self._updated_entry(
            self.payload["events"].get(event_key) or {},
            normalized,
            tradeable,
            side=side,
        )
        self.payload["updated_at"] = datetime.now(timezone.utc).isoformat()
        atomic_write_json(self.path, self.payload)

    def record_outcome(
        self,
        *,
        market_ticker: str,
        event_key: str,
        stage: str,
        side: str | None = None,
    ) -> None:
        stage_value = self._stage_value(stage)
        self.payload["markets"][market_ticker] = self._updated_outcome_entry(
            self.payload["markets"].get(market_ticker) or {},
            stage,
            stage_value,
            side=side,
        )
        self.payload["events"][event_key] = self._updated_outcome_entry(
            self.payload["events"].get(event_key) or {},
            stage,
            stage_value,
            side=side,
        )
        self.payload["updated_at"] = datetime.now(timezone.utc).isoformat()
        atomic_write_json(self.path, self.payload)

    def record_outcome_value(
        self,
        *,
        market_ticker: str,
        event_key: str,
        stage: str,
        outcome_value: float,
        side: str | None = None,
    ) -> None:
        self.payload["markets"][market_ticker] = self._updated_outcome_entry(
            self.payload["markets"].get(market_ticker) or {},
            stage,
            float(outcome_value),
            side=side,
        )
        self.payload["events"][event_key] = self._updated_outcome_entry(
            self.payload["events"].get(event_key) or {},
            stage,
            float(outcome_value),
            side=side,
        )
        self.payload["updated_at"] = datetime.now(timezone.utc).isoformat()
        atomic_write_json(self.path, self.payload)

    def _entry_score(self, entry: dict[str, Any]) -> float:
        avg_score = float(entry.get("avg_score", 0.0) or 0.0)
        tradeable_hits = float(entry.get("tradeable_hits", 0.0) or 0.0)
        samples = float(entry.get("samples", 0.0) or 0.0)
        hit_rate = tradeable_hits / samples if samples > 0 else 0.0
        outcome_score = self._outcome_score(entry)
        return max(0.0, min(1.0, (0.50 * avg_score) + (0.25 * hit_rate) + (0.25 * outcome_score)))

    def _outcome_score(self, entry: dict[str, Any]) -> float:
        preview_hits = float(entry.get("preview_hits", 0.0) or 0.0)
        submit_hits = float(entry.get("submit_hits", 0.0) or 0.0)
        filled_hits = float(entry.get("filled_hits", 0.0) or 0.0)
        profitable_hits = float(entry.get("profitable_hits", 0.0) or 0.0)
        loss_hits = float(entry.get("loss_hits", 0.0) or 0.0)
        blocked_hits = float(entry.get("blocked_hits", 0.0) or 0.0)
        outcome_samples = preview_hits + submit_hits + filled_hits + profitable_hits + loss_hits + blocked_hits
        if outcome_samples <= 0:
            return 0.0
        weighted = (
            (0.25 * preview_hits)
            + (0.40 * submit_hits)
            + (0.85 * filled_hits)
            + (1.00 * profitable_hits)
            - (0.75 * loss_hits)
            - (0.35 * blocked_hits)
        )
        normalized = weighted / outcome_samples
        return max(0.0, min(1.0, normalized))

    def _updated_entry(
        self,
        entry: dict[str, Any],
        score: float,
        tradeable: bool,
        *,
        side: str | None,
    ) -> dict[str, Any]:
        updated = self._apply_entry_update(entry, score, tradeable)
        side_key = self._normalize_side(side)
        if side_key:
            side_entries = dict(updated.get("sides") or {})
            side_entries[side_key] = self._apply_entry_update(side_entries.get(side_key) or {}, score, tradeable)
            updated["sides"] = side_entries
        return updated

    def _updated_outcome_entry(
        self,
        entry: dict[str, Any],
        stage: str,
        stage_value: float,
        *,
        side: str | None,
    ) -> dict[str, Any]:
        updated = dict(entry)
        if stage.startswith("live_order_blocked"):
            updated["blocked_hits"] = int(updated.get("blocked_hits", 0) or 0) + 1
        elif stage == "live_order_preview":
            updated["preview_hits"] = int(updated.get("preview_hits", 0) or 0) + 1
        elif stage == "live_order_submitted":
            updated["submit_hits"] = int(updated.get("submit_hits", 0) or 0) + 1
        elif stage == "order_reconciled_filled":
            updated["filled_hits"] = int(updated.get("filled_hits", 0) or 0) + 1
        elif stage == "position_realized_profit":
            updated["profitable_hits"] = int(updated.get("profitable_hits", 0) or 0) + 1
        elif stage == "position_realized_loss":
            updated["loss_hits"] = int(updated.get("loss_hits", 0) or 0) + 1
        updated["last_outcome_value"] = round(stage_value, 4)
        updated["updated_at"] = datetime.now(timezone.utc).isoformat()
        side_key = self._normalize_side(side)
        if side_key:
            side_entries = dict(updated.get("sides") or {})
            side_entries[side_key] = self._apply_outcome_update(side_entries.get(side_key) or {}, stage, stage_value)
            updated["sides"] = side_entries
        return updated

    def _apply_entry_update(self, entry: dict[str, Any], score: float, tradeable: bool) -> dict[str, Any]:
        samples = int(entry.get("samples", 0) or 0) + 1
        prior_avg = float(entry.get("avg_score", 0.0) or 0.0)
        prior_hits = int(entry.get("tradeable_hits", 0) or 0)
        avg_score = ((prior_avg * (samples - 1)) + score) / max(samples, 1)
        tradeable_hits = prior_hits + (1 if tradeable else 0)
        updated = dict(entry)
        updated.update(
            {
                "samples": samples,
                "avg_score": round(avg_score, 4),
                "tradeable_hits": tradeable_hits,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        return updated

    def _apply_outcome_update(self, entry: dict[str, Any], stage: str, stage_value: float) -> dict[str, Any]:
        updated = dict(entry)
        if stage.startswith("live_order_blocked"):
            updated["blocked_hits"] = int(updated.get("blocked_hits", 0) or 0) + 1
        elif stage == "live_order_preview":
            updated["preview_hits"] = int(updated.get("preview_hits", 0) or 0) + 1
        elif stage == "live_order_submitted":
            updated["submit_hits"] = int(updated.get("submit_hits", 0) or 0) + 1
        updated["last_outcome_value"] = round(stage_value, 4)
        updated["updated_at"] = datetime.now(timezone.utc).isoformat()
        return updated

    def _side_entry(self, entry: dict[str, Any], *, side: str | None) -> dict[str, Any]:
        side_key = self._normalize_side(side)
        if not side_key:
            return entry
        side_entries = entry.get("sides") or {}
        side_entry = side_entries.get(side_key)
        if side_entry:
            return side_entry
        return entry

    def _normalize_side(self, side: str | None) -> str | None:
        value = str(side or "").strip().lower()
        if value in {"yes", "no"}:
            return value
        return None

    def _stage_value(self, stage: str) -> float:
        if stage == "live_order_submitted":
            return 1.0
        if stage == "live_order_preview":
            return 0.5
        if stage.startswith("live_order_blocked"):
            return -0.25
        return 0.0


def summarize_memory_entry(entry: dict[str, Any] | None) -> dict[str, Any]:
    payload = entry or {}
    avg_score = float(payload.get("avg_score", 0.0) or 0.0)
    tradeable_hits = int(payload.get("tradeable_hits", 0) or 0)
    preview_hits = int(payload.get("preview_hits", 0) or 0)
    submit_hits = int(payload.get("submit_hits", 0) or 0)
    filled_hits = int(payload.get("filled_hits", 0) or 0)
    profitable_hits = int(payload.get("profitable_hits", 0) or 0)
    loss_hits = int(payload.get("loss_hits", 0) or 0)
    blocked_hits = int(payload.get("blocked_hits", 0) or 0)
    last_outcome_value = float(payload.get("last_outcome_value", 0.0) or 0.0)
    samples = float(payload.get("samples", 0.0) or 0.0)
    hit_rate = tradeable_hits / samples if samples > 0 else 0.0
    outcome_samples = preview_hits + submit_hits + filled_hits + profitable_hits + loss_hits + blocked_hits
    preview_rate = preview_hits / outcome_samples if outcome_samples > 0 else 0.0
    submit_rate = submit_hits / outcome_samples if outcome_samples > 0 else 0.0
    filled_rate = filled_hits / outcome_samples if outcome_samples > 0 else 0.0
    profitable_rate = profitable_hits / outcome_samples if outcome_samples > 0 else 0.0
    loss_rate = loss_hits / outcome_samples if outcome_samples > 0 else 0.0
    blocked_rate = blocked_hits / outcome_samples if outcome_samples > 0 else 0.0
    if outcome_samples > 0:
        weighted = (
            (0.25 * preview_hits)
            + (0.40 * submit_hits)
            + (0.85 * filled_hits)
            + (1.00 * profitable_hits)
            - (0.75 * loss_hits)
            - (0.35 * blocked_hits)
        )
        outcome_score = max(0.0, min(1.0, weighted / outcome_samples))
    else:
        outcome_score = 0.0
    effective_score = max(0.0, min(1.0, (0.50 * avg_score) + (0.25 * hit_rate) + (0.25 * outcome_score)))
    sample_confidence = max(0.0, min(1.0, samples / 6.0))
    tradable_family_score = max(
        0.0,
        min(
            1.0,
            (0.35 * effective_score)
            + (0.25 * hit_rate)
            + (0.10 * preview_rate)
            + (0.10 * submit_rate)
            + (0.15 * filled_rate)
            + (0.20 * profitable_rate)
            + (0.10 * sample_confidence)
            - (0.20 * blocked_rate)
            - (0.20 * loss_rate),
        ),
    )
    if tradable_family_score >= 0.40:
        trust_label = "trusted"
    elif blocked_rate >= 0.50 and tradable_family_score <= 0.15:
        trust_label = "avoid"
    else:
        trust_label = "neutral"
    return {
        "effective_score": round(effective_score, 4),
        "tradable_family_score": round(tradable_family_score, 4),
        "avg_score": round(avg_score, 4),
        "tradeable_hits": tradeable_hits,
        "tradeable_hit_rate": round(hit_rate, 4),
        "preview_hits": preview_hits,
        "preview_rate": round(preview_rate, 4),
        "submit_hits": submit_hits,
        "submit_rate": round(submit_rate, 4),
        "filled_hits": filled_hits,
        "filled_rate": round(filled_rate, 4),
        "profitable_hits": profitable_hits,
        "profitable_rate": round(profitable_rate, 4),
        "loss_hits": loss_hits,
        "loss_rate": round(loss_rate, 4),
        "blocked_hits": blocked_hits,
        "blocked_rate": round(blocked_rate, 4),
        "last_outcome_value": round(last_outcome_value, 4),
        "samples": int(samples),
        "sample_confidence": round(sample_confidence, 4),
        "outcome_score": round(outcome_score, 4),
        "trust_label": trust_label,
        "updated_at": str(payload.get("updated_at") or ""),
    }
