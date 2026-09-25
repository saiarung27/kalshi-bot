from pathlib import Path
import sys

from repo_bootstrap import bootstrap_repo_python

bootstrap_repo_python(Path(__file__).resolve().parent)

from kalshi_bot.engine import KalshiResearchEngine
from kalshi_bot.config import settings
from kalshi_bot.live_auto import run_live_loop


def main() -> None:
    cli_mode = sys.argv[1].strip().lower() if len(sys.argv) > 1 else settings.bot_mode
    if cli_mode == "live":
        run_live_loop(
            max_cycles=settings.live_autonomous_max_cycles,
            poll_seconds=settings.live_autonomous_poll_seconds,
        )
        return

    engine = KalshiResearchEngine()
    try:
        if cli_mode == "observe":
            engine.observe()
            return
        if cli_mode == "observe-stream":
            engine.observe_stream()
            return
        if cli_mode == "paper":
            engine.paper_trade()
            return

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
