
import os
import json
import time
import requests

from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed

SPOT_URL = "https://api.binance.com"
FUTURES_URL = "https://fapi.binance.com"
TELEGRAM_URL = "https://api.telegram.org"

TOKEN = os.environ["BOT_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]

FOLDER = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(FOLDER, "alerts.json")

session = requests.Session()


def send_telegram(message):
    try:
        r = requests.post(
            f"{TELEGRAM_URL}/bot{TOKEN}/sendMessage",
            data={"chat_id": CHAT_ID, "text": message},
            timeout=20
        )
        r.raise_for_status()
        return r.json().get("ok", False)
    except Exception as e:
        print("Telegram error:", e)
        return False


def get_top_symbols():
    symbols = set()

    for page in (1, 2):
        url = "https://api.coingecko.com/api/v3/coins/markets"

        params = {
            "vs_currency": "usd",
            "order": "market_cap_desc",
            "per_page": 250,
            "page": page,
            "sparkline": "false"
        }

        for attempt in range(3):
            try:
                r = session.get(url, params=params, timeout=20)
                r.raise_for_status()

                for coin in r.json():
                    symbols.add(coin["symbol"].upper())

                break

            except Exception as e:
                print("CoinGecko error:", e)
                time.sleep(10)

    return symbols


def get_binance_symbols():
    top = get_top_symbols()
    markets = []

    print("Getting Binance Spot symbols...")

    try:
        r = session.get(
            SPOT_URL + "/api/v3/exchangeInfo",
            timeout=30
        )
        r.raise_for_status()

        for item in r.json()["symbols"]:
            if (
                item["status"] == "TRADING"
                and item["quoteAsset"] == "USDT"
                and item["baseAsset"] in top
                and item.get("isSpotTradingAllowed", True)
            ):
                markets.append(("SPOT", item["symbol"]))

    except Exception as e:
        print("Spot error:", e)

    print("Getting Binance Futures symbols...")

    try:
        r = session.get(
            FUTURES_URL + "/fapi/v1/exchangeInfo",
            timeout=30
        )
        r.raise_for_status()

        for item in r.json()["symbols"]:
            if (
                item["status"] == "TRADING"
                and item["contractType"] == "PERPETUAL"
                and item["quoteAsset"] == "USDT"
                and item["baseAsset"] in top
            ):
                markets.append(("FUTURES", item["symbol"]))

    except Exception as e:
        print("Futures error:", e)

    return markets


def load_alerts():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r") as f:
                return set(json.load(f))
        except Exception:
            pass

    return set()


def save_alerts(alerts):
    with open(STATE_FILE, "w") as f:
        json.dump(sorted(list(alerts)), f)


def check_market(market):
    market_type, symbol = market

    if market_type == "SPOT":
        url = SPOT_URL + "/api/v3/klines"
    else:
        url = FUTURES_URL + "/fapi/v1/klines"

    try:
        r = session.get(
            url,
            params={
                "symbol": symbol,
                "interval": "15m",
                "limit": 22
            },
            timeout=20
        )
        r.raise_for_status()

        candles = r.json()
        now_ms = int(time.time() * 1000)

        closed = [c for c in candles if int(c[6]) < now_ms]

        if len(closed) < 21:
            return None

        previous = closed[-21:-1]
        current = closed[-1]

        volumes = [float(c[7]) for c in previous]
        average = sum(volumes) / 20
        current_volume = float(current[7])

        if average <= 0:
            return None

        multiple = current_volume / average

        if multiple >= 3:
            return {
                "market": market_type,
                "symbol": symbol,
                "time": int(current[0]),
                "volume": current_volume,
                "average": average,
                "multiple": multiple
            }

    except Exception as e:
        print("Data error:", market_type, symbol, str(e)[:100])

    return None


def scan(markets, alerts):
    print("Scanning", len(markets), "markets...")

    found = 0

    with ThreadPoolExecutor(max_workers=20) as executor:
        futures = [
            executor.submit(check_market, market)
            for market in markets
        ]

        for future in as_completed(futures):
            result = future.result()

            if not result:
                continue

            key = (
                f"{result['market']}:"
                f"{result['symbol']}:"
                f"{result['time']}"
            )

            if key in alerts:
                continue

            candle_time = datetime.fromtimestamp(
                result["time"] / 1000,
                timezone.utc
            ).strftime("%Y-%m-%d %H:%M UTC")

            message = (
                "VOLUME SPIKE ALERT\n\n"
                f"Symbol: {result['symbol']}\n"
                f"Market: {result['market']}\n"
                "Timeframe: 15m\n"
                f"Candle: {candle_time}\n\n"
                f"Volume: {result['volume']:,.2f} USDT\n"
                f"20-candle average: {result['average']:,.2f} USDT\n"
                f"Volume multiple: {result['multiple']:.2f}x\n\n"
                f"https://www.tradingview.com/chart/?symbol=BINANCE:{result['symbol']}"
            )

            if send_telegram(message):
                alerts.add(key)
                save_alerts(alerts)
                found += 1
                print("ALERT:", result["market"], result["symbol"])

    print("Scan finished. New alerts:", found)


def main():
    print("Checking Telegram connection...")

    r = requests.get(
        f"{TELEGRAM_URL}/bot{TOKEN}/getMe",
        timeout=20
    )
    r.raise_for_status()

    if not r.json().get("ok"):
        raise RuntimeError("Invalid Telegram token")

    print("Telegram connection OK")

    print("Loading top 400 cryptocurrencies...")
    markets = get_binance_symbols()

    if not markets:
        raise RuntimeError("No Binance markets found")

    print("Markets loaded:", len(markets))

    alerts = load_alerts()
    scan(markets, alerts)

    print("One-time scan completed.")


if __name__ == "__main__":
    main()
