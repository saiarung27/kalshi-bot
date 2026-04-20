import json

from kalshi_bot.clients.rest import KalshiRestClient


def main() -> None:
    client = KalshiRestClient()
    try:
        if not client.is_authenticated():
            print("Kalshi API credentials are not configured in .env")
            return

        print("Checking authenticated balance...")
        balance = client.get_balance()
        print(json.dumps(balance, indent=2))

        print("\nChecking authenticated positions...")
        positions = client.get_positions()
        print(json.dumps(positions, indent=2))
    finally:
        client.close()


if __name__ == "__main__":
    main()

