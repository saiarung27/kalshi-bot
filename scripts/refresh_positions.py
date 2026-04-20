import json

from kalshi_bot.demo_executor import DemoOrderExecutor


def main() -> None:
    executor = DemoOrderExecutor()
    try:
        if not executor.client.is_authenticated():
            raise SystemExit("API credentials are required to refresh positions")
        summary = executor.refresh_positions()
        print(json.dumps(summary, indent=2))
    finally:
        executor.close()


if __name__ == "__main__":
    main()
