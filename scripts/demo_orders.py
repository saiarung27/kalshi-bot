import argparse
import json

from kalshi_bot.config import settings
from kalshi_bot.demo_executor import DemoOrderExecutor
from kalshi_bot.models import OrderPreviewRequest


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Kalshi demo order operator")
    sub = parser.add_subparsers(dest="command", required=True)

    preview = sub.add_parser("preview")
    _add_order_args(preview)
    preview.add_argument("--submit", action="store_true")

    get_order = sub.add_parser("get-order")
    get_order.add_argument("--order-id", required=True)

    list_orders = sub.add_parser("list-orders")
    list_orders.add_argument("--limit", type=int, default=25)
    list_orders.add_argument("--status", default="")

    cancel = sub.add_parser("cancel-order")
    cancel.add_argument("--order-id", required=True)

    sub.add_parser("reconcile")
    sub.add_parser("positions")
    sub.add_parser("sync")

    return parser


def _add_order_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--ticker", default=settings.order_preview_ticker)
    parser.add_argument("--side", choices=["yes", "no"], default=settings.order_preview_side)
    parser.add_argument("--action", choices=["buy", "sell"], default=settings.order_preview_action)
    parser.add_argument("--count", type=int, default=settings.order_preview_count)
    parser.add_argument("--yes-price", type=int, default=settings.order_preview_yes_price)
    parser.add_argument("--max-cost", type=int, default=settings.order_preview_max_cost)
    parser.add_argument(
        "--time-in-force",
        choices=[
            "fok",
            "ioc",
            "gtc",
            "fill_or_kill",
            "immediate_or_cancel",
            "good_till_canceled",
        ],
        default=settings.order_preview_time_in_force,
    )
    parser.add_argument("--idempotency-key", default=settings.order_preview_idempotency_key)


def _request_from_args(args) -> OrderPreviewRequest:
    if not args.ticker:
        raise SystemExit("Provide --ticker or set ORDER_PREVIEW_TICKER in .env")
    return OrderPreviewRequest(
        ticker=args.ticker,
        side=args.side,
        action=args.action,
        count=args.count,
        yes_price=args.yes_price,
        max_cost=args.max_cost,
        time_in_force=args.time_in_force,
        idempotency_key=args.idempotency_key,
    )


def main() -> None:
    args = build_parser().parse_args()
    executor = DemoOrderExecutor()
    try:
        if args.command == "preview":
            request = _request_from_args(args)
            preview = executor.preview(request)
            print("Market snapshot:")
            print(
                json.dumps(
                    {
                        "ticker": preview["market"].get("ticker"),
                        "title": preview["market"].get("title"),
                        "status": preview["market"].get("status"),
                        "yes_bid_dollars": preview["market"].get("yes_bid_dollars"),
                        "yes_ask_dollars": preview["market"].get("yes_ask_dollars"),
                        "last_price_dollars": preview["market"].get("last_price_dollars"),
                    },
                    indent=2,
                )
            )
            print("\nOrder payload preview:")
            print(json.dumps(preview["payload"], indent=2))
            print("\nOrderbook snapshot:")
            print(json.dumps(preview["orderbook"], indent=2))
            if not args.submit:
                print("\nPreview only. Add --submit to send this order.")
                return
            if not executor.client.is_authenticated():
                raise SystemExit("API credentials are required to submit orders")
            response = executor.submit(request)
            print("\nCreate-order response:")
            print(json.dumps(response, indent=2))
            return

        if not executor.client.is_authenticated():
            raise SystemExit("API credentials are required for authenticated order commands")

        if args.command == "get-order":
            print(json.dumps(executor.fetch_order(args.order_id), indent=2))
        elif args.command == "list-orders":
            status = args.status.strip() or None
            print(json.dumps(executor.fetch_orders(limit=args.limit, status=status), indent=2))
        elif args.command == "cancel-order":
            print(json.dumps(executor.cancel(args.order_id), indent=2))
        elif args.command == "reconcile":
            transitions = executor.reconcile_orders()
            print(json.dumps({"transitions": transitions}, indent=2))
        elif args.command == "positions":
            print(json.dumps(executor.refresh_positions(), indent=2))
        elif args.command == "sync":
            print(json.dumps(executor.sync(), indent=2))
    finally:
        executor.close()


if __name__ == "__main__":
    main()
