"""Read a quote, the current equity and the size of one order page. Never submit commands."""

import os

from fd_paper_sdk import PaperClient


def main():
    with PaperClient(os.environ["FD_PAPER_KEY"], port=int(os.getenv("FD_PAPER_PORT", "38981"))) as client:
        snapshot = client.markets("BTCUSDT", limit=10)
        bitcoin = next(m for m in snapshot["markets"] if m["symbol"] == "BTCUSDT")
        print("Snapshot", snapshot["time"], "BTCUSDT", bitcoin["price"])
        print("Practice equity", client.portfolio()["equity"], "USDT")
        print("Orders in first page", len(client.orders()["items"]))


if __name__ == "__main__":
    main()
