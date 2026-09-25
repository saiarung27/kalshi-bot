#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import subprocess
from collections import deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from repo_bootstrap import bootstrap_repo_python

bootstrap_repo_python(Path(__file__).resolve().parents[1])

from kalshi_bot.config import settings
from kalshi_bot.utils.persistence import load_json_file


ROOT = Path(__file__).resolve().parents[1]


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _parse_dt(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _age_seconds(value: Any) -> float | None:
    parsed = _parse_dt(value)
    if parsed is None:
        return None
    return max(0.0, (datetime.now(timezone.utc) - parsed).total_seconds())


def _read_jsonl_tail(path: Path, limit: int) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    try:
        for line in _tail_lines(path, limit):
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    except OSError:
        return []
    return rows


def _tail_text(path: Path, limit: int) -> list[str]:
    if not path.exists():
        return []
    try:
        return _tail_lines(path, limit)
    except OSError:
        return []


def _tail_lines(path: Path, limit: int, *, block_size: int = 65536) -> list[str]:
    if limit <= 0:
        return []
    chunks: deque[bytes] = deque()
    lines_found = 0
    with path.open("rb") as fh:
        fh.seek(0, 2)
        position = fh.tell()
        while position > 0 and lines_found <= limit:
            read_size = min(block_size, position)
            position -= read_size
            fh.seek(position)
            chunk = fh.read(read_size)
            chunks.appendleft(chunk)
            lines_found += chunk.count(b"\n")
    data = b"".join(chunks)
    return data.decode("utf-8", errors="replace").splitlines()[-limit:]


def _process_rows() -> list[dict[str, Any]]:
    proc = subprocess.run(
        ["ps", "-ax", "-o", "pid,etime,command"],
        capture_output=True,
        text=True,
        check=False,
    )
    rows: list[dict[str, Any]] = []
    needles = ("scripts/live_observe.py", "main.py observe", "main.py paper", "status_dashboard.py")
    for line in proc.stdout.splitlines()[1:]:
        if not any(needle in line for needle in needles):
            continue
        parts = line.strip().split(None, 2)
        if len(parts) < 3:
            continue
        rows.append({"pid": parts[0], "etime": parts[1], "command": parts[2]})
    return rows


def _candidate_summary(candidate: dict[str, Any] | None) -> dict[str, Any] | None:
    if not candidate:
        return None
    return {
        "ticker": candidate.get("market_ticker"),
        "side": candidate.get("trade_side"),
        "edge_bps": _safe_float(candidate.get("edge_bps")),
        "confidence": _safe_float(candidate.get("confidence")),
        "execution_quality_score": _safe_float(candidate.get("execution_quality_score")),
        "entry_price": _safe_float(candidate.get("entry_price")),
        "exit_price": _safe_float(candidate.get("exit_price")),
        "executable": bool(candidate.get("executable")),
    }


def build_snapshot() -> dict[str, Any]:
    observe_rows = _read_jsonl_tail(settings.observe_log_file, 200)
    delta_rows = _read_jsonl_tail(settings.observe_delta_log_file, 200)
    alert_rows = _read_jsonl_tail(settings.observe_alert_log_file, 100)
    assist_rows = _read_jsonl_tail(settings.live_assist_queue_log_file, 20)
    order_rows = _read_jsonl_tail(settings.order_log_file, 20)
    signal_rows = _read_jsonl_tail(settings.signal_journal_file, 50)
    calibration_rows = _read_jsonl_tail(settings.calibration_journal_file, 200)
    paper_rows = _read_jsonl_tail(settings.paper_telemetry_file, 50)
    latest_observe = observe_rows[-1] if observe_rows else {}
    latest_delta = delta_rows[-1] if delta_rows else {}
    latest_assist = assist_rows[-1] if assist_rows else {}
    risk_state = load_json_file(str(settings.live_risk_state_file), default={}) or {}
    trade_state = load_json_file(str(settings.live_trade_state_file), default={}) or {}
    position_ledger = load_json_file(str(settings.position_ledger_file), default={}) or {}
    order_ledger = load_json_file(str(settings.order_ledger_file), default={}) or {}
    live_trades = [
        row for row in trade_state.get("trades", [])
        if str(row.get("status") or "") in {"pending_entry", "open", "pending_exit"}
    ]
    positions = position_ledger.get("positions") or []
    realized_pnl = sum(_safe_float(row.get("realized_pnl_dollars")) for row in positions)
    exposure = sum(_safe_float(row.get("market_exposure_dollars")) for row in positions)
    fees_paid = sum(_safe_float(row.get("fees_paid_dollars")) for row in positions)
    wins = sum(1 for row in positions if _safe_float(row.get("realized_pnl_dollars")) > 0)
    losses = sum(1 for row in positions if _safe_float(row.get("realized_pnl_dollars")) < 0)
    order_rows_ledger = order_ledger.get("orders") or []
    executed_orders = [
        row for row in order_rows_ledger
        if str(row.get("status") or "").lower() in {"executed", "filled"}
    ]
    profit_gate_counts: dict[str, int] = {}
    profit_gate_latest: list[dict[str, Any]] = []
    for row in signal_rows:
        context = row.get("signal_context") or {}
        profitability = context.get("profitability") or {}
        if not profitability:
            continue
        for blocker in profitability.get("blockers") or []:
            profit_gate_counts[str(blocker)] = profit_gate_counts.get(str(blocker), 0) + 1
        profit_gate_latest.append(
            {
                "ticker": row.get("ticker"),
                "stage": row.get("stage"),
                "ok": bool(profitability.get("ok")),
                "net_edge_cents": _safe_float(profitability.get("net_edge_cents")),
                "spread_cents": _safe_float(profitability.get("spread_cents")),
                "reward_risk": _safe_float(profitability.get("reward_risk")),
                "blockers": profitability.get("blockers") or [],
            }
        )
    recent_signal_counts: dict[str, int] = {}
    for row in signal_rows:
        stage = str(row.get("stage") or "unknown")
        recent_signal_counts[stage] = recent_signal_counts.get(stage, 0) + 1
    latest_paper = paper_rows[-1] if paper_rows else {}
    paper_skip_counts: dict[str, int] = {}
    paper_profit_examples: list[dict[str, Any]] = []
    paper_micro_counts: dict[str, int] = {}
    paper_micro_examples: list[dict[str, Any]] = []
    paper_kelly_examples: list[dict[str, Any]] = []
    for row in paper_rows:
        for reason, count in (row.get("entry_skip_reason_counts") or {}).items():
            paper_skip_counts[str(reason)] = paper_skip_counts.get(str(reason), 0) + int(count or 0)
        for attempt in row.get("entry_attempts") or []:
            profitability = attempt.get("profitability") or {}
            microstructure = attempt.get("microstructure") or {}
            for blocker in microstructure.get("blockers") or []:
                paper_micro_counts[str(blocker)] = paper_micro_counts.get(str(blocker), 0) + 1
            if microstructure:
                paper_micro_examples.append(
                    {
                        "ticker": attempt.get("ticker"),
                        "reason": attempt.get("reason"),
                        "toxicity_score": _safe_float(microstructure.get("toxicity_score")),
                        "entropy": _safe_float(microstructure.get("entropy")),
                        "book_imbalance": _safe_float(microstructure.get("book_imbalance")),
                        "logit_move": _safe_float(microstructure.get("logit_move")),
                        "blockers": microstructure.get("blockers") or [],
                    }
                )
            kelly = attempt.get("kelly") or {}
            if kelly:
                paper_kelly_examples.append(
                    {
                        "ticker": attempt.get("ticker"),
                        "reason": attempt.get("reason"),
                        "raw_fraction": _safe_float(kelly.get("raw_fraction")),
                        "capped_fraction": _safe_float(kelly.get("capped_fraction")),
                        "cash": _safe_float(kelly.get("cash")),
                        "contracts": int(kelly.get("contracts") or 0),
                    }
                )
            if not profitability:
                continue
            paper_profit_examples.append(
                {
                    "ticker": attempt.get("ticker"),
                    "reason": attempt.get("reason"),
                    "net_edge_cents": _safe_float(profitability.get("net_edge_cents")),
                    "spread_cents": _safe_float(profitability.get("spread_cents")),
                    "estimated_cost_cents": _safe_float(profitability.get("estimated_cost_cents")),
                    "reward_risk": _safe_float(profitability.get("reward_risk")),
                    "blockers": profitability.get("blockers") or [],
                }
            )

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "config": {
            "env": settings.kalshi_env,
            "bot_mode": settings.bot_mode,
            "observe_use_streams": settings.observe_use_streams,
            "observe_tracked_market_limit": settings.observe_tracked_market_limit,
            "live_order_submit_enabled": settings.live_order_submit_enabled,
            "live_autonomous_enabled": settings.live_autonomous_enabled,
            "live_autonomous_submit_enabled": settings.live_autonomous_submit_enabled,
            "live_order_max_cost_cents": settings.live_order_max_cost_cents,
            "live_profitability_gate_enabled": settings.live_profitability_gate_enabled,
            "live_min_net_edge_cents": settings.live_min_net_edge_cents,
            "live_max_spread_cents": settings.live_max_spread_cents,
            "live_min_reward_risk": settings.live_min_reward_risk,
            "live_microstructure_gate_enabled": settings.live_microstructure_gate_enabled,
            "paper_realistic_execution": settings.paper_realistic_execution,
            "paper_use_observe_universe": settings.paper_use_observe_universe,
            "paper_min_net_edge_cents": settings.paper_min_net_edge_cents,
            "paper_microstructure_gate_enabled": settings.paper_microstructure_gate_enabled,
            "paper_kelly_sizing_enabled": settings.paper_kelly_sizing_enabled,
        },
        "processes": _process_rows(),
        "observe": {
            "latest_recorded_at": latest_observe.get("recorded_at"),
            "age_seconds": _age_seconds(latest_observe.get("recorded_at")),
            "cycle": latest_observe.get("cycle"),
            "scanned_count": latest_observe.get("scanned_count", 0),
            "candidate_count": latest_observe.get("candidate_count", 0),
            "tradeable_count": latest_observe.get("tradeable_count", 0),
            "quoted_count": latest_observe.get("quoted_count", 0),
            "warm_count": latest_observe.get("warm_count", 0),
            "duration_seconds": latest_observe.get("duration_seconds", 0),
            "screen_reason_counts": latest_observe.get("screen_reason_counts", {}),
            "top_candidates": [
                _candidate_summary(row) for row in latest_observe.get("top_candidates", [])[:8]
            ],
            "top_tradeable_candidates": [
                _candidate_summary(row) for row in latest_observe.get("top_tradeable_candidates", [])[:8]
            ],
        },
        "deltas": {
            "latest_recorded_at": latest_delta.get("recorded_at"),
            "new_count": len(latest_delta.get("new_candidates") or []),
            "improving_count": len(latest_delta.get("improving_candidates") or []),
            "deteriorating_count": len(latest_delta.get("deteriorating_candidates") or []),
            "strongest_edge": _candidate_summary(latest_delta.get("strongest_edge")),
            "strongest_confidence": _candidate_summary(latest_delta.get("strongest_confidence")),
        },
        "alerts": {
            "latest": alert_rows[-8:],
            "count_tail": len(alert_rows),
        },
        "assist": {
            "latest_recorded_at": latest_assist.get("recorded_at"),
            "queue_count": len(latest_assist.get("queue") or []),
            "queue": (latest_assist.get("queue") or [])[:8],
            "global_risk_gate": latest_assist.get("global_risk_gate", {}),
        },
        "risk": risk_state,
        "trades": {
            "active_count": len(live_trades),
            "active": live_trades,
            "cooldowns": trade_state.get("cooldowns", {}),
            "family_cooldowns": trade_state.get("family_cooldowns", {}),
            "consecutive_loss_count": trade_state.get("consecutive_loss_count", 0),
            "updated_at": trade_state.get("updated_at"),
        },
        "profitability": {
            "realized_pnl_dollars": round(realized_pnl, 4),
            "open_exposure_dollars": round(exposure, 4),
            "fees_paid_dollars": round(fees_paid, 4),
            "wins": wins,
            "losses": losses,
            "executed_orders": len(executed_orders),
            "profit_gate_blockers_tail": dict(
                sorted(profit_gate_counts.items(), key=lambda item: (-item[1], item[0]))[:8]
            ),
            "profit_gate_latest": profit_gate_latest[-8:],
        },
        "paper": {
            "latest_recorded_at": latest_paper.get("recorded_at"),
            "age_seconds": _age_seconds(latest_paper.get("recorded_at")),
            "cycles_tail": len(paper_rows),
            "latest_cycle": latest_paper.get("cycle", 0),
            "scanned_count": latest_paper.get("scanned_count", 0),
            "candidate_count": latest_paper.get("candidate_count", 0),
            "opened_count": latest_paper.get("opened_count", 0),
            "closed_count": latest_paper.get("closed_count", 0),
            "cash": _safe_float(latest_paper.get("cash")),
            "equity": _safe_float(latest_paper.get("equity")),
            "open_positions": latest_paper.get("open_positions", 0),
            "skip_reason_counts_tail": dict(
                sorted(paper_skip_counts.items(), key=lambda item: (-item[1], item[0]))[:8]
            ),
            "profit_examples": paper_profit_examples[-8:],
            "micro_blockers_tail": dict(
                sorted(paper_micro_counts.items(), key=lambda item: (-item[1], item[0]))[:8]
            ),
            "micro_examples": paper_micro_examples[-8:],
            "kelly_examples": paper_kelly_examples[-8:],
        },
        "calibration": {
            "rows_tail": len(calibration_rows),
            "latest": calibration_rows[-8:],
            "opened_tail": sum(1 for row in calibration_rows if str(row.get("action") or "") == "open"),
            "skipped_tail": sum(1 for row in calibration_rows if str(row.get("action") or "") != "open"),
        },
        "orders": {
            "latest": order_rows[-5:],
        },
        "signals": {
            "stage_counts_tail": recent_signal_counts,
            "latest": signal_rows[-8:],
        },
        "logs": {
            "runtime_tail": _tail_text(settings.runtime_log_file, 40),
            "observe_stdout_tail": _tail_text(ROOT / "logs" / "live_observe.out", 80),
            "live_auto_tail": _tail_text(ROOT / "logs" / "live_auto.out", 80),
            "paper_tail": _tail_text(ROOT / "logs" / "paper.out", 80),
        },
    }


HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Kalshi Bot Status</title>
  <style>
    :root { color-scheme: dark; --bg:#111317; --panel:#1c2128; --muted:#8f9aa8; --text:#f2f5f8; --good:#42d392; --warn:#ffca5f; --bad:#ff6b6b; --line:#303946; }
    body { margin:0; font-family: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background:var(--bg); color:var(--text); }
    header { padding:20px 24px 12px; border-bottom:1px solid var(--line); display:flex; justify-content:space-between; gap:16px; align-items:flex-end; }
    h1 { margin:0; font-size:22px; font-weight:700; }
    main { padding:20px 24px 32px; display:grid; gap:16px; }
    .grid { display:grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap:16px; }
    .panel { background:var(--panel); border:1px solid var(--line); border-radius:8px; padding:16px; min-width:0; }
    .panel h2 { margin:0 0 12px; font-size:14px; color:var(--muted); text-transform:uppercase; letter-spacing:.08em; }
    .metric { font-size:28px; font-weight:750; margin:2px 0 4px; }
    .subtle { color:var(--muted); font-size:13px; }
    .row { display:flex; justify-content:space-between; gap:12px; padding:7px 0; border-top:1px solid rgba(255,255,255,.06); }
    .row:first-of-type { border-top:0; }
    .ok { color:var(--good); } .warn { color:var(--warn); } .bad { color:var(--bad); }
    table { width:100%; border-collapse:collapse; font-size:13px; }
    th, td { text-align:left; padding:8px; border-top:1px solid rgba(255,255,255,.06); vertical-align:top; }
    th { color:var(--muted); font-weight:600; }
    code, pre { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
    pre { margin:0; white-space:pre-wrap; word-break:break-word; color:#d7dde5; max-height:360px; overflow:auto; font-size:12px; line-height:1.45; }
    .pill { display:inline-flex; align-items:center; padding:3px 8px; border:1px solid var(--line); border-radius:999px; font-size:12px; color:var(--muted); margin:2px 4px 2px 0; }
  </style>
</head>
<body>
  <header>
    <div><h1>Kalshi Bot Status</h1><div class="subtle" id="stamp">Loading...</div></div>
    <div class="subtle">Auto-refreshes every 5 seconds</div>
  </header>
  <main id="app"></main>
  <script>
    const fmtAge = seconds => {
      if (seconds === null || seconds === undefined) return 'unknown';
      if (seconds < 60) return `${Math.round(seconds)}s ago`;
      if (seconds < 3600) return `${Math.round(seconds / 60)}m ago`;
      return `${(seconds / 3600).toFixed(1)}h ago`;
    };
    const num = value => Number(value || 0).toLocaleString();
    const money = cents => `$${(Number(cents || 0) / 100).toFixed(2)}`;
    const esc = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
    const statusClass = snap => {
      const running = (snap.processes || []).some(p =>
        p.command.includes('live_observe.py') || p.command.includes('main.py observe')
      );
      const fresh = Number(snap.observe.age_seconds || 999999) < 120;
      if (running && fresh) return ['ok', 'Running'];
      if (running) return ['warn', 'Running, stale telemetry'];
      return ['bad', 'Not running'];
    };
    const candidateRows = rows => (rows || []).filter(Boolean).map(row => `
      <tr><td><code>${esc(row.ticker)}</code></td><td>${esc(row.side || '')}</td><td>${Number(row.edge_bps || 0).toFixed(0)}</td><td>${Number(row.confidence || 0).toFixed(2)}</td><td>${Number(row.execution_quality_score || 0).toFixed(2)}</td><td>${row.executable ? 'yes' : 'no'}</td></tr>
    `).join('') || '<tr><td colspan="6" class="subtle">none</td></tr>';
    const profitRows = rows => (rows || []).map(row => `
      <tr><td><code>${esc(row.ticker)}</code></td><td>${row.ok ? 'yes' : 'no'}</td><td>${Number(row.net_edge_cents || 0).toFixed(2)}c</td><td>${Number(row.spread_cents || 0).toFixed(2)}c</td><td>${Number(row.reward_risk || 0).toFixed(2)}</td><td>${esc((row.blockers || []).join(', ') || 'none')}</td></tr>
    `).join('') || '<tr><td colspan="6" class="subtle">none yet</td></tr>';
    const paperRows = rows => (rows || []).map(row => `
      <tr><td><code>${esc(row.ticker)}</code></td><td>${Number(row.net_edge_cents || 0).toFixed(2)}c</td><td>${Number(row.spread_cents || 0).toFixed(2)}c</td><td>${Number(row.estimated_cost_cents || 0).toFixed(2)}c</td><td>${Number(row.reward_risk || 0).toFixed(2)}</td><td>${esc((row.blockers || []).join(', ') || row.reason || 'none')}</td></tr>
    `).join('') || '<tr><td colspan="6" class="subtle">none yet</td></tr>';
    const microRows = rows => (rows || []).map(row => `
      <tr><td><code>${esc(row.ticker)}</code></td><td>${Number(row.toxicity_score || 0).toFixed(2)}</td><td>${Number(row.entropy || 0).toFixed(2)}</td><td>${Number(row.book_imbalance || 0).toFixed(2)}</td><td>${Number(row.logit_move || 0).toFixed(2)}</td><td>${esc((row.blockers || []).join(', ') || row.reason || 'none')}</td></tr>
    `).join('') || '<tr><td colspan="6" class="subtle">none yet</td></tr>';
    const kellyRows = rows => (rows || []).map(row => `
      <tr><td><code>${esc(row.ticker)}</code></td><td>${Number(row.raw_fraction || 0).toFixed(4)}</td><td>${Number(row.capped_fraction || 0).toFixed(4)}</td><td>$${Number(row.cash || 0).toFixed(2)}</td><td>${num(row.contracts)}</td><td>${esc(row.reason || '')}</td></tr>
    `).join('') || '<tr><td colspan="6" class="subtle">none yet</td></tr>';
    const calibrationRows = rows => (rows || []).map(row => `
      <tr><td><code>${esc(row.ticker)}</code></td><td>${esc(row.action || '')}</td><td>${Number(row.model_probability || 0).toFixed(3)}</td><td>${Number(row.market_probability || 0).toFixed(3)}</td><td>${Number(row.confidence || 0).toFixed(2)}</td><td>${esc(row.decision_reason || 'eligible')}</td></tr>
    `).join('') || '<tr><td colspan="6" class="subtle">none yet</td></tr>';
    const render = snap => {
      const [cls, label] = statusClass(snap);
      document.getElementById('stamp').textContent = `Generated ${new Date(snap.generated_at).toLocaleString()}`;
      const proc = (snap.processes || []).map(p => `<div class="row"><span><code>${esc(p.pid)}</code> ${esc(p.etime)}</span><span>${esc(p.command)}</span></div>`).join('') || '<div class="subtle">No bot/dashboard process found.</div>';
      const reasons = Object.entries(snap.observe.screen_reason_counts || {}).sort((a,b)=>b[1]-a[1]).slice(0,8).map(([k,v]) => `<span class="pill">${esc(k)}: ${num(v)}</span>`).join('') || '<span class="subtle">none</span>';
      const profitBlockers = Object.entries(snap.profitability.profit_gate_blockers_tail || {}).map(([k,v]) => `<span class="pill">${esc(k)}: ${num(v)}</span>`).join('') || '<span class="subtle">none</span>';
      const paperSkips = Object.entries(snap.paper.skip_reason_counts_tail || {}).map(([k,v]) => `<span class="pill">${esc(k)}: ${num(v)}</span>`).join('') || '<span class="subtle">none</span>';
      const microBlockers = Object.entries(snap.paper.micro_blockers_tail || {}).map(([k,v]) => `<span class="pill">${esc(k)}: ${num(v)}</span>`).join('') || '<span class="subtle">none</span>';
      const logTail = [...(snap.logs.paper_tail || []), ...(snap.logs.live_auto_tail || []), ...(snap.logs.observe_stdout_tail || []), ...(snap.logs.runtime_tail || []).slice(-20)].slice(-100).join('\\n');
      document.getElementById('app').innerHTML = `
        <section class="grid">
          <div class="panel"><h2>Runtime</h2><div class="metric ${cls}">${label}</div><div class="subtle">observe telemetry ${fmtAge(snap.observe.age_seconds)}</div></div>
          <div class="panel"><h2>Observe Cycle</h2><div class="metric">${num(snap.observe.cycle)}</div><div class="subtle">${num(snap.observe.scanned_count)} scanned, ${num(snap.observe.tradeable_count)} tradeable</div></div>
          <div class="panel"><h2>Candidates</h2><div class="metric">${num(snap.observe.candidate_count)}</div><div class="subtle">${num(snap.assist.queue_count)} in assisted queue</div></div>
          <div class="panel"><h2>Trading Gates</h2><div class="metric ${snap.config.live_order_submit_enabled ? 'warn' : 'ok'}">${snap.config.live_order_submit_enabled ? 'Submit On' : 'Submit Off'}</div><div class="subtle">autonomous ${snap.config.live_autonomous_enabled ? 'enabled' : 'disabled'}, max ${money(snap.config.live_order_max_cost_cents)}</div></div>
        </section>
        <section class="grid">
          <div class="panel"><h2>Profitability</h2>
            <div class="metric ${Number(snap.profitability.realized_pnl_dollars || 0) >= 0 ? 'ok' : 'bad'}">$${Number(snap.profitability.realized_pnl_dollars || 0).toFixed(3)}</div>
            <div class="subtle">realized PnL, fees $${Number(snap.profitability.fees_paid_dollars || 0).toFixed(3)}, exposure $${Number(snap.profitability.open_exposure_dollars || 0).toFixed(2)}</div>
          </div>
          <div class="panel"><h2>Trade Results</h2>
            <div class="metric">${num(snap.profitability.wins)} / ${num(snap.profitability.losses)}</div>
            <div class="subtle">wins / losses across venue position ledger, ${num(snap.profitability.executed_orders)} executed orders</div>
          </div>
          <div class="panel"><h2>Profit Gate</h2>
            <div class="metric ${snap.config.live_profitability_gate_enabled ? 'ok' : 'warn'}">${snap.config.live_profitability_gate_enabled ? 'On' : 'Off'}</div>
            <div class="subtle">net ${Number(snap.config.live_min_net_edge_cents || 0).toFixed(1)}c, spread <= ${Number(snap.config.live_max_spread_cents || 0).toFixed(1)}c, RR >= ${Number(snap.config.live_min_reward_risk || 0).toFixed(1)}</div>
          </div>
          <div class="panel"><h2>Loss Brakes</h2>
            <div class="metric ${Number(snap.trades.consecutive_loss_count || 0) > 0 ? 'warn' : 'ok'}">${num(snap.trades.consecutive_loss_count)}</div>
            <div class="subtle">family cooldowns: ${Object.keys(snap.trades.family_cooldowns || {}).length}</div>
          </div>
        </section>
        <section class="grid">
          <div class="panel"><h2>Paper Sim</h2>
            <div class="metric ${Number(snap.paper.opened_count || 0) > 0 ? 'warn' : 'ok'}">${num(snap.paper.opened_count)}</div>
            <div class="subtle">opened last cycle, ${num(snap.paper.candidate_count)} candidates, telemetry ${fmtAge(snap.paper.age_seconds)}</div>
          </div>
          <div class="panel"><h2>Paper Equity</h2>
            <div class="metric ${Number(snap.paper.equity || 0) >= 1000 ? 'ok' : 'bad'}">$${Number(snap.paper.equity || 0).toFixed(2)}</div>
            <div class="subtle">cash $${Number(snap.paper.cash || 0).toFixed(2)}, open positions ${num(snap.paper.open_positions)}</div>
          </div>
          <div class="panel"><h2>Paper Mode</h2>
            <div class="metric ${snap.config.paper_realistic_execution ? 'ok' : 'warn'}">${snap.config.paper_realistic_execution ? 'Realistic' : 'Loose'}</div>
            <div class="subtle">micro ${snap.config.paper_microstructure_gate_enabled ? 'on' : 'off'}, Kelly ${snap.config.paper_kelly_sizing_enabled ? 'on' : 'off'}</div>
          </div>
          <div class="panel"><h2>Paper Cycle</h2>
            <div class="metric">${num(snap.paper.latest_cycle)}</div>
            <div class="subtle">${num(snap.paper.scanned_count)} scanned, ${num(snap.paper.closed_count)} closed last cycle</div>
          </div>
        </section>
        <section class="grid">
          <div class="panel"><h2>Config</h2>
            <div class="row"><span>env</span><b>${esc(snap.config.env)}</b></div>
            <div class="row"><span>mode</span><b>${esc(snap.config.bot_mode)}</b></div>
            <div class="row"><span>streams</span><b>${snap.config.observe_use_streams ? 'on' : 'off'}</b></div>
            <div class="row"><span>tracked limit</span><b>${num(snap.config.observe_tracked_market_limit)}</b></div>
          </div>
          <div class="panel"><h2>Risk State</h2>
            <div class="row"><span>kill switch</span><b class="${snap.risk.kill_switch_enabled ? 'bad' : 'ok'}">${snap.risk.kill_switch_enabled ? 'on' : 'off'}</b></div>
            <div class="row"><span>reason</span><span>${esc(snap.risk.kill_switch_reason || 'none')}</span></div>
            <div class="row"><span>baseline day</span><span>${esc(snap.risk.baseline_day || '')}</span></div>
            <div class="row"><span>updated</span><span>${esc(snap.risk.updated_at || '')}</span></div>
          </div>
          <div class="panel"><h2>Live Trades</h2>
            <div class="metric">${num(snap.trades.active_count)}</div>
            <div class="subtle">ticker cooldowns: ${Object.keys(snap.trades.cooldowns || {}).length}, family cooldowns: ${Object.keys(snap.trades.family_cooldowns || {}).length}</div>
          </div>
          <div class="panel"><h2>Processes</h2>${proc}</div>
        </section>
        <section class="panel"><h2>Screen Reasons</h2>${reasons}</section>
        <section class="panel"><h2>Profit Gate Blockers</h2>${profitBlockers}</section>
        <section class="panel"><h2>Paper Skip Reasons</h2>${paperSkips}</section>
        <section class="panel"><h2>Microstructure Blockers</h2>${microBlockers}</section>
        <section class="panel"><h2>Paper Profit Checks</h2><table><thead><tr><th>Ticker</th><th>Net Edge</th><th>Spread</th><th>Cost</th><th>RR</th><th>Blockers</th></tr></thead><tbody>${paperRows(snap.paper.profit_examples)}</tbody></table></section>
        <section class="panel"><h2>Microstructure Checks</h2><table><thead><tr><th>Ticker</th><th>Toxicity</th><th>Entropy</th><th>Imbalance</th><th>Logit Move</th><th>Blockers</th></tr></thead><tbody>${microRows(snap.paper.micro_examples)}</tbody></table></section>
        <section class="panel"><h2>Kelly Sizing</h2><table><thead><tr><th>Ticker</th><th>Raw</th><th>Capped</th><th>Cash</th><th>Contracts</th><th>Reason</th></tr></thead><tbody>${kellyRows(snap.paper.kelly_examples)}</tbody></table></section>
        <section class="panel"><h2>Calibration Journal</h2><div class="subtle">${num(snap.calibration.rows_tail)} recent rows, ${num(snap.calibration.opened_tail)} opens, ${num(snap.calibration.skipped_tail)} skips</div><table><thead><tr><th>Ticker</th><th>Action</th><th>Model P</th><th>Market P</th><th>Conf</th><th>Reason</th></tr></thead><tbody>${calibrationRows(snap.calibration.latest)}</tbody></table></section>
        <section class="panel"><h2>Latest Profit Checks</h2><table><thead><tr><th>Ticker</th><th>OK</th><th>Net Edge</th><th>Spread</th><th>RR</th><th>Blockers</th></tr></thead><tbody>${profitRows(snap.profitability.profit_gate_latest)}</tbody></table></section>
        <section class="grid">
          <div class="panel"><h2>Top Candidates</h2><table><thead><tr><th>Ticker</th><th>Side</th><th>Edge</th><th>Conf</th><th>XQ</th><th>Exec</th></tr></thead><tbody>${candidateRows(snap.observe.top_candidates)}</tbody></table></div>
          <div class="panel"><h2>Tradeable Candidates</h2><table><thead><tr><th>Ticker</th><th>Side</th><th>Edge</th><th>Conf</th><th>XQ</th><th>Exec</th></tr></thead><tbody>${candidateRows(snap.observe.top_tradeable_candidates)}</tbody></table></div>
        </section>
        <section class="panel"><h2>Recent Log Tail</h2><pre>${esc(logTail || 'No logs yet.')}</pre></section>
      `;
    };
    async function refresh() {
      try {
        const response = await fetch('/api/status', {cache:'no-store'});
        render(await response.json());
      } catch (err) {
        document.getElementById('app').innerHTML = `<section class="panel"><h2>Error</h2><pre>${esc(err)}</pre></section>`;
      }
    }
    refresh();
    setInterval(refresh, 5000);
  </script>
</body>
</html>
"""


class DashboardHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/status":
            payload = json.dumps(build_snapshot(), default=str).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if path not in {"/", "/index.html"}:
            self.send_error(404)
            return
        payload = HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: Any) -> None:
        return


def main() -> int:
    parser = argparse.ArgumentParser(description="Local browser dashboard for Kalshi bot status")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), DashboardHandler)
    print(f"Kalshi status dashboard listening on http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping dashboard")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
