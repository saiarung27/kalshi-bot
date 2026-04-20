import json

from kalshi_bot.demo_executor import DemoOrderExecutor


def main() -> None:
    executor = DemoOrderExecutor()
    try:
        if not executor.client.is_authenticated():
            raise SystemExit("API credentials are required to reconcile orders")
        transitions = executor.reconcile_orders()
        print(json.dumps({"transitions": transitions}, indent=2))
    finally:
        executor.close()


if __name__ == "__main__":
    main()
