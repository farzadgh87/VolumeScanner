
import os
import json
import time
import getpass
import requests
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed

FOLDER = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(FOLDER, "config.json")
STATE_FILE = os.path.join(FOLDER, "alerts.json")

SPOT_URL = "https://api.binance.com"
FUTURES_URL = "https://fapi.binance.com"
TELEGRAM_URL = "https://api.telegram.org"

session = requests.Session()


def load_config():
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "r") as f:
            return json.load(f)

    print("Telegram setup")
    token = input("Enter your NEW bot token: ").strip()
    chat_id = input("Telegram Chat ID [75219048]: ").strip() or "75219048"

    config = {"token": token, "chat_id": chat_id}
    with open(CONFIG_FILE, "w") as f:
        json.dump(config, f)

    return config


config = load_config()
TOKEN = config["token"]
CHAT_ID = config["chat_id"]


def send_telegram(message):
    url = f"{TELEGRAM_URL}/bot{TOKEN}/sendMessage"
    try:
        r = requests.post(
            url,
            data={"chat_id": CHAT_ID, "text": message},
            timeout=15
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
                coins = r.json()
                for coin in coins:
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
        data = session.get(
            SPOT_URL + "/api/v3/exchangeInfo", timeout=30
        ).json()

        for item in data["symbols"]:
            if (item["status"] == "TRADING"
                and item["quoteAsset"] == "USDT"
                and item["baseAsset"] in top
                and item.get("isSpotTradingAllowed", True)):
                markets.append(("SPOT", item["symbol"]))
    except Exception as e:
        print("Spot exchange error:", e)

    print("Getting Binance Futures symbols...")
    try:
        data = session.get(
            FUTURES_URL + "/fapi/v1/exchangeInfo", timeout=30
        ).json()

        for item in data["symbols"]:
            if (item["status"] == "TRADING"
                and item["contractType"] == "PERPETUAL"
                and item["quoteAsset"] == "USDT"
                and item["baseAsset"] in top):
                markets.append(("FUTURES", item["symbol"]))
    except Exception as e:
        print("Futures exchange error:", e)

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
        json.dump(list(alerts), f)


def check_market(market):
    market_type, symbol = market

    if market_type == "SPOT":
        url = SPOT_URL + "/api/v3/klines"
    else:
        url = FUTURES_URL + "/fapi/v1/klines"

    try:
        r = session.get(
            url,
            params={"symbol": symbol, "interval": "15m", "limit": 22},
            timeout=15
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
            candle_time = int(current[0])
            return {
                "market": market_type,
                "symbol": symbol,
                "time": candle_time,
                "volume": current_volume,
                "average": average,
                "multiple": multiple
            }

    except Exception as e:
        print("Data error:", market_type, symbol, str(e)[:100])

    return None


def scan(markets, alerts):
    print("\nScanning", len(markets), "markets...")

    found = 0

    with ThreadPoolExecutor(max_workers=20) as executor:
        futures = [executor.submit(check_market, m) for m in markets]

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
                result["time"] / 1000, timezone.utc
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

    test = requests.get(
        f"{TELEGRAM_URL}/bot{TOKEN}/getMe", timeout=15
    )
    test.raise_for_status()

    if not test.json().get("ok"):
        print("Telegram token is invalid.")
        return

    send_telegram("Volume Spike Scanner: Scanner Started!")

    print("Loading top 400 cryptocurrencies...")
    markets = get_binance_symbols()

    if not markets:
        print("No Binance markets found. Check internet connection.")
        return

    print("Markets loaded:", len(markets))

    alerts = load_alerts()

    while True:
        scan(markets, alerts)

        now = time.time()
        wait = 900 - (now % 900) + 10

        print(
            "Next scan in",
            int(wait // 60),
            "minutes."
        )

        time.sleep(wait)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nScanner stopped.")
