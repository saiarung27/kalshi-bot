from __future__ import annotations

from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

load_dotenv()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    bot_mode: Literal["observe", "paper", "live"] = Field(default="observe", alias="BOT_MODE")
    kalshi_env: Literal["demo", "prod"] = Field(default="demo", alias="KALSHI_ENV")
    kalshi_api_key_id: str = Field(default="", alias="KALSHI_API_KEY_ID")
    kalshi_private_key_path: str = Field(default="", alias="KALSHI_PRIVATE_KEY_PATH")
    request_timeout_seconds: float = Field(default=10.0, alias="KALSHI_REQUEST_TIMEOUT_SECONDS")
    ws_timeout_seconds: float = Field(default=15.0, alias="KALSHI_WS_TIMEOUT_SECONDS")
    observe_poll_seconds: float = Field(default=30.0, alias="OBSERVE_POLL_SECONDS")
    observe_max_cycles: int = Field(default=0, alias="OBSERVE_MAX_CYCLES")
    observe_log_path: str = Field(default="data/observe_runs.jsonl", alias="OBSERVE_LOG_PATH")
    observe_delta_log_path: str = Field(default="data/observe_deltas.jsonl", alias="OBSERVE_DELTA_LOG_PATH")
    observe_alert_log_path: str = Field(default="data/observe_alerts.jsonl", alias="OBSERVE_ALERT_LOG_PATH")
    observe_blocker_log_path: str = Field(default="data/observe_blockers.jsonl", alias="OBSERVE_BLOCKER_LOG_PATH")
    observe_near_miss_log_path: str = Field(default="data/observe_near_misses.jsonl", alias="OBSERVE_NEAR_MISS_LOG_PATH")
    observe_near_miss_family_memory_path: str = Field(
        default="data/observe_near_miss_family_memory.json",
        alias="OBSERVE_NEAR_MISS_FAMILY_MEMORY_PATH",
    )
    observe_blocker_memory_limit: int = Field(default=50, alias="OBSERVE_BLOCKER_MEMORY_LIMIT")
    observe_use_streams: bool = Field(default=True, alias="OBSERVE_USE_STREAMS")
    observe_stream_flush_seconds: float = Field(default=1.0, alias="OBSERVE_STREAM_FLUSH_SECONDS")
    observe_verbose_logs: bool = Field(default=True, alias="OBSERVE_VERBOSE_LOGS")
    observe_event_seed_limit: int = Field(default=200, alias="OBSERVE_EVENT_SEED_LIMIT")
    observe_seed_market_limit: int = Field(default=250, alias="OBSERVE_SEED_MARKET_LIMIT")
    observe_seed_market_pages: int = Field(default=5, alias="OBSERVE_SEED_MARKET_PAGES")
    observe_seed_orderbook_probe_count: int = Field(default=75, alias="OBSERVE_SEED_ORDERBOOK_PROBE_COUNT")
    observe_tracked_market_limit: int = Field(default=75, alias="OBSERVE_TRACKED_MARKET_LIMIT")
    observe_allow_ask_only_signals: bool = Field(default=True, alias="OBSERVE_ALLOW_ASK_ONLY_SIGNALS")
    observe_reseed_seconds: float = Field(default=60.0, alias="OBSERVE_RESEED_SECONDS")
    observe_orderbook_enrich_top_n: int = Field(default=12, alias="OBSERVE_ORDERBOOK_ENRICH_TOP_N")
    observe_min_quoted_slots: int = Field(default=10, alias="OBSERVE_MIN_QUOTED_SLOTS")
    observe_min_plain_slots: int = Field(default=15, alias="OBSERVE_MIN_PLAIN_SLOTS")
    observe_near_miss_slots: int = Field(default=8, alias="OBSERVE_NEAR_MISS_SLOTS")
    observe_max_markets_per_event: int = Field(default=2, alias="OBSERVE_MAX_MARKETS_PER_EVENT")
    observe_trusted_event_bonus_slots: int = Field(default=1, alias="OBSERVE_TRUSTED_EVENT_BONUS_SLOTS")
    observe_avoid_event_penalty_slots: int = Field(default=1, alias="OBSERVE_AVOID_EVENT_PENALTY_SLOTS")
    observe_prefer_max_title_legs: int = Field(default=4, alias="OBSERVE_PREFER_MAX_TITLE_LEGS")
    observe_collection_penalty: float = Field(default=0.75, alias="OBSERVE_COLLECTION_PENALTY")
    observe_liquidity_memory_path: str = Field(default="data/observe_liquidity_memory.json", alias="OBSERVE_LIQUIDITY_MEMORY_PATH")
    observe_liquidity_memory_market_weight: float = Field(default=1.0, alias="OBSERVE_LIQUIDITY_MEMORY_MARKET_WEIGHT")
    observe_liquidity_memory_event_weight: float = Field(default=0.7, alias="OBSERVE_LIQUIDITY_MEMORY_EVENT_WEIGHT")
    observe_tradable_family_bonus_weight: float = Field(default=1.5, alias="OBSERVE_TRADABLE_FAMILY_BONUS_WEIGHT")
    live_assist_tradable_family_score_weight: float = Field(default=25.0, alias="LIVE_ASSIST_TRADABLE_FAMILY_SCORE_WEIGHT")
    observe_alert_min_edge_bps: float = Field(default=50.0, alias="OBSERVE_ALERT_MIN_EDGE_BPS")
    observe_alert_min_confidence: float = Field(default=0.30, alias="OBSERVE_ALERT_MIN_CONFIDENCE")
    observe_alert_min_trend_score: float = Field(default=20.0, alias="OBSERVE_ALERT_MIN_TREND_SCORE")
    observe_execution_min_score: float = Field(default=0.58, alias="OBSERVE_EXECUTION_MIN_SCORE")
    observe_execution_min_bid_ratio: float = Field(default=0.35, alias="OBSERVE_EXECUTION_MIN_BID_RATIO")
    observe_ask_only_max_entry_price: float = Field(default=0.80, alias="OBSERVE_ASK_ONLY_MAX_ENTRY_PRICE")
    observe_ask_only_min_edge_bps: float = Field(default=0.0, alias="OBSERVE_ASK_ONLY_MIN_EDGE_BPS")
    observe_ask_only_min_execution_quality: float = Field(
        default=0.10,
        alias="OBSERVE_ASK_ONLY_MIN_EXECUTION_QUALITY",
    )
    observe_ask_only_min_entry_size: float = Field(default=10.0, alias="OBSERVE_ASK_ONLY_MIN_ENTRY_SIZE")
    observe_quoted_blocked_min_edge_bps: float = Field(default=0.0, alias="OBSERVE_QUOTED_BLOCKED_MIN_EDGE_BPS")
    observe_quoted_blocked_min_execution_quality: float = Field(
        default=0.10,
        alias="OBSERVE_QUOTED_BLOCKED_MIN_EXECUTION_QUALITY",
    )
    observe_quoted_blocked_max_entry_price: float = Field(
        default=0.80,
        alias="OBSERVE_QUOTED_BLOCKED_MAX_ENTRY_PRICE",
    )
    observe_quoted_blocked_max_spread_shortfall: float = Field(
        default=0.20,
        alias="OBSERVE_QUOTED_BLOCKED_MAX_SPREAD_SHORTFALL",
    )
    observe_quoted_blocked_min_bid_support_ratio: float = Field(
        default=0.20,
        alias="OBSERVE_QUOTED_BLOCKED_MIN_BID_SUPPORT_RATIO",
    )
    observe_quoted_blocked_min_exit_bid_size: float = Field(
        default=10.0,
        alias="OBSERVE_QUOTED_BLOCKED_MIN_EXIT_BID_SIZE",
    )
    live_observe_enable_user_stream: bool = Field(default=True, alias="LIVE_OBSERVE_ENABLE_USER_STREAM")
    live_order_max_cost_cents: int = Field(default=500, alias="LIVE_ORDER_MAX_COST_CENTS")
    live_order_allowlist_ticker: str = Field(default="", alias="LIVE_ORDER_ALLOWLIST_TICKER")
    live_order_submit_enabled: bool = Field(default=False, alias="LIVE_ORDER_SUBMIT_ENABLED")
    live_autonomous_enabled: bool = Field(default=False, alias="LIVE_AUTONOMOUS_ENABLED")
    live_autonomous_submit_enabled: bool = Field(default=False, alias="LIVE_AUTONOMOUS_SUBMIT_ENABLED")
    live_autonomous_poll_seconds: float = Field(default=30.0, alias="LIVE_AUTONOMOUS_POLL_SECONDS")
    live_autonomous_max_cycles: int = Field(default=0, alias="LIVE_AUTONOMOUS_MAX_CYCLES")
    live_autonomous_candidate_cooldown_minutes: int = Field(
        default=60,
        alias="LIVE_AUTONOMOUS_CANDIDATE_COOLDOWN_MINUTES",
    )
    live_autonomous_queue_top: int = Field(default=5, alias="LIVE_AUTONOMOUS_QUEUE_TOP")
    live_profit_take_pct: float = Field(default=0.12, alias="LIVE_PROFIT_TAKE_PCT")
    live_stop_loss_pct: float = Field(default=0.08, alias="LIVE_STOP_LOSS_PCT")
    live_max_hold_minutes: int = Field(default=240, alias="LIVE_MAX_HOLD_MINUTES")
    live_stop_loss_cooldown_minutes: int = Field(default=180, alias="LIVE_STOP_LOSS_COOLDOWN_MINUTES")
    live_profitability_gate_enabled: bool = Field(default=True, alias="LIVE_PROFITABILITY_GATE_ENABLED")
    live_min_net_edge_cents: float = Field(default=3.0, alias="LIVE_MIN_NET_EDGE_CENTS")
    live_max_spread_cents: float = Field(default=1.0, alias="LIVE_MAX_SPREAD_CENTS")
    live_min_reward_risk: float = Field(default=1.5, alias="LIVE_MIN_REWARD_RISK")
    live_max_cost_fraction_of_target: float = Field(default=0.40, alias="LIVE_MAX_COST_FRACTION_OF_TARGET")
    live_estimated_round_trip_fee_cents: float = Field(default=4.0, alias="LIVE_ESTIMATED_ROUND_TRIP_FEE_CENTS")
    live_microstructure_gate_enabled: bool = Field(default=True, alias="LIVE_MICROSTRUCTURE_GATE_ENABLED")
    live_min_entropy: float = Field(default=0.25, alias="LIVE_MIN_ENTROPY")
    live_max_book_imbalance: float = Field(default=0.92, alias="LIVE_MAX_BOOK_IMBALANCE")
    live_max_logit_move: float = Field(default=0.80, alias="LIVE_MAX_LOGIT_MOVE")
    live_loss_family_cooldown_minutes: int = Field(default=360, alias="LIVE_LOSS_FAMILY_COOLDOWN_MINUTES")
    live_max_consecutive_losses: int = Field(default=2, alias="LIVE_MAX_CONSECUTIVE_LOSSES")
    live_trade_state_path: str = Field(default="data/live_trade_state.json", alias="LIVE_TRADE_STATE_PATH")
    live_min_balance_dollars: float = Field(default=25.0, alias="LIVE_MIN_BALANCE_DOLLARS")
    live_daily_loss_cap_dollars: float = Field(default=25.0, alias="LIVE_DAILY_LOSS_CAP_DOLLARS")
    live_max_total_exposure_dollars: float = Field(default=25.0, alias="LIVE_MAX_TOTAL_EXPOSURE_DOLLARS")
    live_max_ticker_exposure_dollars: float = Field(default=10.0, alias="LIVE_MAX_TICKER_EXPOSURE_DOLLARS")
    live_max_open_positions: int = Field(default=1, alias="LIVE_MAX_OPEN_POSITIONS")
    live_max_open_orders: int = Field(default=1, alias="LIVE_MAX_OPEN_ORDERS")
    live_max_orders_per_hour: int = Field(default=4, alias="LIVE_MAX_ORDERS_PER_HOUR")
    live_auto_halt_on_reconcile_mismatch: bool = Field(
        default=True,
        alias="LIVE_AUTO_HALT_ON_RECONCILE_MISMATCH",
    )
    live_risk_state_path: str = Field(default="data/live_risk_state.json", alias="LIVE_RISK_STATE_PATH")
    live_assist_queue_window_minutes: int = Field(default=30, alias="LIVE_ASSIST_QUEUE_WINDOW_MINUTES")
    live_assist_queue_log_path: str = Field(default="data/live_assist_queue.jsonl", alias="LIVE_ASSIST_QUEUE_LOG_PATH")
    live_assist_only_tradeable: bool = Field(default=True, alias="LIVE_ASSIST_ONLY_TRADEABLE")
    live_assist_require_execution_history: bool = Field(default=True, alias="LIVE_ASSIST_REQUIRE_EXECUTION_HISTORY")
    live_assist_max_implied_yes_ask: float = Field(default=0.95, alias="LIVE_ASSIST_MAX_IMPLIED_YES_ASK")
    live_assist_max_spread: float = Field(default=0.10, alias="LIVE_ASSIST_MAX_SPREAD")
    live_assist_min_top_book_contracts: float = Field(default=10.0, alias="LIVE_ASSIST_MIN_TOP_BOOK_CONTRACTS")
    live_assist_min_depth_contracts: float = Field(default=25.0, alias="LIVE_ASSIST_MIN_DEPTH_CONTRACTS")
    live_assist_depth_window_cents: int = Field(default=2, alias="LIVE_ASSIST_DEPTH_WINDOW_CENTS")
    live_assist_min_execution_samples: int = Field(default=3, alias="LIVE_ASSIST_MIN_EXECUTION_SAMPLES")
    live_assist_min_execution_score: float = Field(default=0.15, alias="LIVE_ASSIST_MIN_EXECUTION_SCORE")
    live_assist_min_tradable_family_score: float = Field(default=0.10, alias="LIVE_ASSIST_MIN_TRADABLE_FAMILY_SCORE")
    live_assist_min_edge_bps: float = Field(default=25.0, alias="LIVE_ASSIST_MIN_EDGE_BPS")
    live_capable_watch_enabled: bool = Field(default=True, alias="LIVE_CAPABLE_WATCH_ENABLED")
    live_capable_watch_max_blockers: int = Field(default=2, alias="LIVE_CAPABLE_WATCH_MAX_BLOCKERS")
    live_capable_watch_log_path: str = Field(default="data/live_capable_watch.jsonl", alias="LIVE_CAPABLE_WATCH_LOG_PATH")
    operator_dashboard_event_log_path: str = Field(
        default="data/operator_dashboard_events.jsonl",
        alias="OPERATOR_DASHBOARD_EVENT_LOG_PATH",
    )
    operator_attention_alert_log_path: str = Field(
        default="data/operator_attention_alerts.jsonl",
        alias="OPERATOR_ATTENTION_ALERT_LOG_PATH",
    )
    operator_attention_min_score: float = Field(default=60.0, alias="OPERATOR_ATTENTION_MIN_SCORE")
    operator_readiness_alert_cooldown_seconds: int = Field(
        default=300,
        alias="OPERATOR_READINESS_ALERT_COOLDOWN_SECONDS",
    )
    operator_attention_trend_log_path: str = Field(
        default="data/operator_attention_trend_alerts.jsonl",
        alias="OPERATOR_ATTENTION_TREND_LOG_PATH",
    )
    operator_attention_trend_min_delta: float = Field(default=5.0, alias="OPERATOR_ATTENTION_TREND_MIN_DELTA")
    operator_attention_overview_log_path: str = Field(
        default="data/operator_attention_overview_events.jsonl",
        alias="OPERATOR_ATTENTION_OVERVIEW_LOG_PATH",
    )
    operator_control_center_log_path: str = Field(
        default="data/operator_control_center_events.jsonl",
        alias="OPERATOR_CONTROL_CENTER_LOG_PATH",
    )
    operator_control_center_pulse_log_path: str = Field(
        default="data/operator_control_center_pulse_events.jsonl",
        alias="OPERATOR_CONTROL_CENTER_PULSE_LOG_PATH",
    )
    operator_brief_log_path: str = Field(
        default="data/operator_brief_events.jsonl",
        alias="OPERATOR_BRIEF_LOG_PATH",
    )
    operator_next_actions_log_path: str = Field(
        default="data/operator_next_actions_events.jsonl",
        alias="OPERATOR_NEXT_ACTIONS_LOG_PATH",
    )
    operator_timeline_log_path: str = Field(
        default="data/operator_timeline_events.jsonl",
        alias="OPERATOR_TIMELINE_LOG_PATH",
    )
    operator_timeline_pulse_log_path: str = Field(
        default="data/operator_timeline_pulse_events.jsonl",
        alias="OPERATOR_TIMELINE_PULSE_LOG_PATH",
    )
    operator_timeline_focus_log_path: str = Field(
        default="data/operator_timeline_focus_events.jsonl",
        alias="OPERATOR_TIMELINE_FOCUS_LOG_PATH",
    )
    operator_timeline_overview_log_path: str = Field(
        default="data/operator_timeline_overview_events.jsonl",
        alias="OPERATOR_TIMELINE_OVERVIEW_LOG_PATH",
    )
    operator_mission_control_log_path: str = Field(
        default="data/operator_mission_control_events.jsonl",
        alias="OPERATOR_MISSION_CONTROL_LOG_PATH",
    )
    operator_mission_control_pulse_log_path: str = Field(
        default="data/operator_mission_control_pulse_events.jsonl",
        alias="OPERATOR_MISSION_CONTROL_PULSE_LOG_PATH",
    )
    operator_handoff_log_path: str = Field(
        default="data/operator_handoff_events.jsonl",
        alias="OPERATOR_HANDOFF_LOG_PATH",
    )
    operator_handoff_pulse_log_path: str = Field(
        default="data/operator_handoff_pulse_events.jsonl",
        alias="OPERATOR_HANDOFF_PULSE_LOG_PATH",
    )
    signal_journal_path: str = Field(default="data/signal_journal.jsonl", alias="SIGNAL_JOURNAL_PATH")
    calibration_journal_path: str = Field(default="data/calibration_journal.jsonl", alias="CALIBRATION_JOURNAL_PATH")
    research_market_limit: int = Field(default=25, alias="RESEARCH_MARKET_LIMIT")
    research_min_volume: float = Field(default=100.0, alias="RESEARCH_MIN_VOLUME")
    research_min_edge_bps: float = Field(default=0.0, alias="RESEARCH_MIN_EDGE_BPS")
    research_price_floor: float = Field(default=0.10, alias="RESEARCH_PRICE_FLOOR")
    research_price_ceiling: float = Field(default=0.90, alias="RESEARCH_PRICE_CEILING")
    paper_market_blacklist: str = Field(default="", alias="PAPER_MARKET_BLACKLIST")
    paper_starting_cash: float = Field(default=1000.0, alias="PAPER_STARTING_CASH")
    paper_max_cycles: int = Field(default=0, alias="PAPER_MAX_CYCLES")
    paper_poll_seconds: float = Field(default=30.0, alias="PAPER_POLL_SECONDS")
    paper_max_open_positions: int = Field(default=3, alias="PAPER_MAX_OPEN_POSITIONS")
    paper_allocation_per_trade: float = Field(default=100.0, alias="PAPER_ALLOCATION_PER_TRADE")
    paper_profit_take_pct: float = Field(default=0.12, alias="PAPER_PROFIT_TAKE_PCT")
    paper_stop_loss_pct: float = Field(default=0.08, alias="PAPER_STOP_LOSS_PCT")
    paper_max_hold_cycles: int = Field(default=6, alias="PAPER_MAX_HOLD_CYCLES")
    paper_stop_loss_cooldown_cycles: int = Field(default=3, alias="PAPER_STOP_LOSS_COOLDOWN_CYCLES")
    paper_use_streams: bool = Field(default=True, alias="PAPER_USE_STREAMS")
    paper_use_observe_universe: bool = Field(default=True, alias="PAPER_USE_OBSERVE_UNIVERSE")
    paper_stream_flush_seconds: float = Field(default=1.0, alias="PAPER_STREAM_FLUSH_SECONDS")
    paper_max_entry_price: float = Field(default=0.80, alias="PAPER_MAX_ENTRY_PRICE")
    paper_max_spread: float = Field(default=0.08, alias="PAPER_MAX_SPREAD")
    paper_entry_slippage: float = Field(default=0.01, alias="PAPER_ENTRY_SLIPPAGE")
    paper_exit_slippage: float = Field(default=0.01, alias="PAPER_EXIT_SLIPPAGE")
    paper_fee_bps: float = Field(default=25.0, alias="PAPER_FEE_BPS")
    paper_realistic_execution: bool = Field(default=True, alias="PAPER_REALISTIC_EXECUTION")
    paper_fee_per_contract_cents: float = Field(default=2.0, alias="PAPER_FEE_PER_CONTRACT_CENTS")
    paper_min_net_edge_cents: float = Field(default=3.0, alias="PAPER_MIN_NET_EDGE_CENTS")
    paper_estimated_round_trip_fee_cents: float = Field(default=4.0, alias="PAPER_ESTIMATED_ROUND_TRIP_FEE_CENTS")
    paper_min_reward_risk: float = Field(default=1.5, alias="PAPER_MIN_REWARD_RISK")
    paper_max_cost_fraction_of_target: float = Field(default=0.40, alias="PAPER_MAX_COST_FRACTION_OF_TARGET")
    paper_min_top_book_contracts: float = Field(default=1.0, alias="PAPER_MIN_TOP_BOOK_CONTRACTS")
    paper_microstructure_gate_enabled: bool = Field(default=True, alias="PAPER_MICROSTRUCTURE_GATE_ENABLED")
    paper_min_entropy: float = Field(default=0.20, alias="PAPER_MIN_ENTROPY")
    paper_max_book_imbalance: float = Field(default=0.95, alias="PAPER_MAX_BOOK_IMBALANCE")
    paper_max_logit_move: float = Field(default=1.00, alias="PAPER_MAX_LOGIT_MOVE")
    paper_kelly_sizing_enabled: bool = Field(default=True, alias="PAPER_KELLY_SIZING_ENABLED")
    paper_kelly_fraction: float = Field(default=0.10, alias="PAPER_KELLY_FRACTION")
    paper_kelly_max_fraction: float = Field(default=0.05, alias="PAPER_KELLY_MAX_FRACTION")
    paper_verbose_logs: bool = Field(default=True, alias="PAPER_VERBOSE_LOGS")
    paper_state_path: str = Field(default="data/paper_state.json", alias="PAPER_STATE_PATH")
    paper_trades_path: str = Field(default="data/paper_trades.jsonl", alias="PAPER_TRADES_PATH")
    order_preview_ticker: str = Field(default="", alias="ORDER_PREVIEW_TICKER")
    order_preview_side: Literal["yes", "no"] = Field(default="yes", alias="ORDER_PREVIEW_SIDE")
    order_preview_action: Literal["buy", "sell"] = Field(default="buy", alias="ORDER_PREVIEW_ACTION")
    order_preview_count: int = Field(default=1, alias="ORDER_PREVIEW_COUNT")
    order_preview_max_cost: int = Field(default=100, alias="ORDER_PREVIEW_MAX_COST")
    order_preview_yes_price: int = Field(default=50, alias="ORDER_PREVIEW_YES_PRICE")
    order_preview_time_in_force: str = Field(
        default="immediate_or_cancel",
        alias="ORDER_PREVIEW_TIME_IN_FORCE",
    )
    order_preview_idempotency_key: str = Field(default="", alias="ORDER_PREVIEW_IDEMPOTENCY_KEY")
    order_log_path: str = Field(default="data/order_responses.jsonl", alias="ORDER_LOG_PATH")
    order_ledger_path: str = Field(default="data/order_ledger.json", alias="ORDER_LEDGER_PATH")
    position_ledger_path: str = Field(default="data/position_ledger.json", alias="POSITION_LEDGER_PATH")
    user_stream_log_path: str = Field(default="data/user_stream_events.jsonl", alias="USER_STREAM_LOG_PATH")
    runtime_log_path: str = Field(default="logs/kalshi_bot.log", alias="RUNTIME_LOG_PATH")
    paper_telemetry_path: str = Field(default="data/paper_telemetry.jsonl", alias="PAPER_TELEMETRY_PATH")

    @property
    def rest_base_url(self) -> str:
        if self.kalshi_env == "prod":
            return "https://api.elections.kalshi.com/trade-api/v2"
        return "https://demo-api.kalshi.co/trade-api/v2"

    @property
    def ws_url(self) -> str:
        if self.kalshi_env == "prod":
            return "wss://api.elections.kalshi.com/trade-api/ws/v2"
        return "wss://demo-api.kalshi.co/trade-api/ws/v2"

    @property
    def private_key_file(self) -> Path | None:
        if not self.kalshi_private_key_path:
            return None
        return Path(self.kalshi_private_key_path).expanduser().resolve()

    @property
    def observe_log_file(self) -> Path:
        return Path(self.observe_log_path).expanduser()

    @property
    def observe_delta_log_file(self) -> Path:
        return Path(self.observe_delta_log_path).expanduser()

    @property
    def observe_alert_log_file(self) -> Path:
        return Path(self.observe_alert_log_path).expanduser()

    @property
    def observe_blocker_log_file(self) -> Path:
        return Path(self.observe_blocker_log_path).expanduser()

    @property
    def observe_near_miss_log_file(self) -> Path:
        return Path(self.observe_near_miss_log_path).expanduser()

    @property
    def observe_near_miss_family_memory_file(self) -> Path:
        return Path(self.observe_near_miss_family_memory_path).expanduser()

    @property
    def observe_liquidity_memory_file(self) -> Path:
        return Path(self.observe_liquidity_memory_path).expanduser()

    @property
    def paper_state_file(self) -> Path:
        return Path(self.paper_state_path).expanduser()

    @property
    def paper_trades_file(self) -> Path:
        return Path(self.paper_trades_path).expanduser()

    @property
    def order_log_file(self) -> Path:
        return Path(self.order_log_path).expanduser()

    @property
    def order_ledger_file(self) -> Path:
        return Path(self.order_ledger_path).expanduser()

    @property
    def position_ledger_file(self) -> Path:
        return Path(self.position_ledger_path).expanduser()

    @property
    def user_stream_log_file(self) -> Path:
        return Path(self.user_stream_log_path).expanduser()

    @property
    def runtime_log_file(self) -> Path:
        return Path(self.runtime_log_path).expanduser()

    @property
    def paper_telemetry_file(self) -> Path:
        return Path(self.paper_telemetry_path).expanduser()

    @property
    def live_risk_state_file(self) -> Path:
        return Path(self.live_risk_state_path).expanduser()

    @property
    def live_trade_state_file(self) -> Path:
        return Path(self.live_trade_state_path).expanduser()

    @property
    def live_assist_queue_log_file(self) -> Path:
        return Path(self.live_assist_queue_log_path).expanduser()

    @property
    def live_capable_watch_log_file(self) -> Path:
        return Path(self.live_capable_watch_log_path).expanduser()

    @property
    def operator_dashboard_event_log_file(self) -> Path:
        return Path(self.operator_dashboard_event_log_path).expanduser()

    @property
    def operator_attention_alert_log_file(self) -> Path:
        return Path(self.operator_attention_alert_log_path).expanduser()

    @property
    def operator_attention_trend_log_file(self) -> Path:
        return Path(self.operator_attention_trend_log_path).expanduser()

    @property
    def operator_attention_overview_log_file(self) -> Path:
        return Path(self.operator_attention_overview_log_path).expanduser()

    @property
    def operator_control_center_log_file(self) -> Path:
        return Path(self.operator_control_center_log_path).expanduser()

    @property
    def operator_control_center_pulse_log_file(self) -> Path:
        return Path(self.operator_control_center_pulse_log_path).expanduser()

    @property
    def operator_brief_log_file(self) -> Path:
        return Path(self.operator_brief_log_path).expanduser()

    @property
    def operator_next_actions_log_file(self) -> Path:
        return Path(self.operator_next_actions_log_path).expanduser()

    @property
    def operator_timeline_log_file(self) -> Path:
        return Path(self.operator_timeline_log_path).expanduser()

    @property
    def operator_timeline_pulse_log_file(self) -> Path:
        return Path(self.operator_timeline_pulse_log_path).expanduser()

    @property
    def operator_timeline_focus_log_file(self) -> Path:
        return Path(self.operator_timeline_focus_log_path).expanduser()

    @property
    def operator_timeline_overview_log_file(self) -> Path:
        return Path(self.operator_timeline_overview_log_path).expanduser()

    @property
    def operator_mission_control_log_file(self) -> Path:
        return Path(self.operator_mission_control_log_path).expanduser()

    @property
    def operator_mission_control_pulse_log_file(self) -> Path:
        return Path(self.operator_mission_control_pulse_log_path).expanduser()

    @property
    def operator_handoff_log_file(self) -> Path:
        return Path(self.operator_handoff_log_path).expanduser()

    @property
    def operator_handoff_pulse_log_file(self) -> Path:
        return Path(self.operator_handoff_pulse_log_path).expanduser()

    @property
    def signal_journal_file(self) -> Path:
        return Path(self.signal_journal_path).expanduser()

    @property
    def calibration_journal_file(self) -> Path:
        return Path(self.calibration_journal_path).expanduser()


settings = Settings()
