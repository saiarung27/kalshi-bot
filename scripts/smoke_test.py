from kalshi_bot.clients.rest import KalshiRestClient


def main() -> None:
    client = KalshiRestClient()

    print("Checking market discovery...")
    markets = client.get_markets_list(limit=5)
    print(f"Loaded {len(markets)} markets")

    if not markets:
        print("No markets returned")
        return

    first = markets[0]
    ticker = first.get("ticker")
    print(f"First ticker: {ticker}")

    if ticker:
        book = client.get_market_orderbook(ticker)
        print(f"Orderbook keys: {sorted(book.keys())}")

    if client.is_authenticated():
        balance = client.get_balance()
        print(f"Balance response keys: {sorted(balance.keys())}")
    else:
        print("Skipping balance check because API credentials are not configured")

    print("Smoke test complete")


if __name__ == "__main__":
    main()
