import argparse

from kalshi_bot.user_stream import UserStreamMonitor


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Stream authenticated Kalshi user order and position activity")
    parser.add_argument("--market-ticker", action="append", dest="market_tickers")
    parser.add_argument("--no-fills", action="store_true")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    monitor = UserStreamMonitor()
    try:
        monitor.consume(
            market_tickers=args.market_tickers,
            include_fills=not args.no_fills,
        )
    except RuntimeError as exc:
        raise SystemExit(str(exc))


if __name__ == "__main__":
    main()
