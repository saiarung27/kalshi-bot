import sys

from kalshi_bot.engine import KalshiResearchEngine
from kalshi_bot.config import settings


def main() -> None:
    engine = KalshiResearchEngine()
    try:
        cli_mode = sys.argv[1].strip().lower() if len(sys.argv) > 1 else settings.bot_mode
        if cli_mode == "observe":
            engine.observe()
            return
        if cli_mode == "observe-stream":
            engine.observe_stream()
            return
        if cli_mode == "paper":
            engine.paper_trade()
            return
        if cli_mode == "live":
            raise SystemExit(
                "Autonomous live mode is not enabled. Use scripts/live_small_order.py for a hard-capped manual live test."
            )

        snapshots = engine.scan()
        opportunities = engine.find_opportunities(snapshots)

        print(f"Scanned {len(snapshots)} markets")
        print(f"Found {len(opportunities)} research candidates")
        for idx, item in enumerate(opportunities[:10], 1):
            print(
                f"{idx}. {item.market_ticker} | price={item.last_price:.3f} "
                f"| bid={item.yes_bid:.3f} | ask={item.yes_ask:.3f} | volume={item.volume:.0f}"
            )
    finally:
        engine.shutdown()


if __name__ == "__main__":
    main()
