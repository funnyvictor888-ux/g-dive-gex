#!/usr/bin/env python3
"""
binance_executor.py — Binance Futures (USDT-M) read+write API client.
Deribit executor pattern'i uyarlamasi, python-binance kutuphanesi.
Mode flag BINANCE_MODE env: dry (default, mock) / live (prod API).
LIVE write operations ek BINANCE_WRITE_CONFIRM=yes flag gerekir (kaza koruma).
"""
import os
import json
import logging
from typing import Dict, List, Optional
from binance.client import Client

logger = logging.getLogger(__name__)

MODE = os.environ.get("BINANCE_MODE", "dry").lower()
API_URL = os.environ.get("BINANCE_API_URL", "https://fapi.binance.com")
SYMBOL = "BTCUSDT"

if MODE not in ("dry", "live"):
    raise ValueError(f"BINANCE_MODE invalid: {MODE} (allowed: dry, live)")

# Live mode sanity: URL gercekten prod olmali
if MODE == "live" and "testnet" in API_URL:
    raise ValueError("MODE=live ama API_URL testnet gosteriyor - celiski")

_client: Optional[Client] = None

def get_client() -> Optional[Client]:
    """DRY modda None doner (API hic cagrilmaz), LIVE modda Client cache'li doner."""
    global _client
    if MODE == "dry":
        return None
    if _client is None:
        key = os.environ.get("BINANCE_API_KEY")
        secret = os.environ.get("BINANCE_API_SECRET")
        if not key or not secret:
            raise RuntimeError("BINANCE_API_KEY/SECRET env yok, LIVE calisamaz")
        _client = Client(key, secret)
    return _client


def _confirm_live_write():
    """Live write ops icin ekstra opt-in. Kaza koruma."""
    if MODE != "live":
        return
    if os.environ.get("BINANCE_WRITE_CONFIRM") != "yes":
        raise RuntimeError(
            "LIVE write blocked: export BINANCE_WRITE_CONFIRM=yes to proceed"
        )


# ─── READ operations ───

def ping() -> Dict:
    if MODE == "dry":
        return {"dry": True, "mock": "ping OK"}
    c = get_client()
    c.ping()
    t = c.get_server_time()
    return {"serverTime": t["serverTime"]}


def get_account() -> Dict:
    if MODE == "dry":
        return {"dry": True, "totalWalletBalance": "0.00",
                "availableBalance": "0.00", "canTrade": True}
    c = get_client()
    acc = c.futures_account()
    return {
        "totalWalletBalance": acc["totalWalletBalance"],
        "availableBalance": acc["availableBalance"],
        "totalUnrealizedProfit": acc["totalUnrealizedProfit"],
        "totalMarginBalance": acc["totalMarginBalance"],
        "canTrade": acc["canTrade"],
    }


def get_positions(symbol: str = SYMBOL) -> List[Dict]:
    if MODE == "dry":
        return []
    c = get_client()
    acc = c.futures_account()
    return [p for p in acc["positions"]
            if float(p["positionAmt"]) != 0 and p["symbol"] == symbol]


def get_open_orders(symbol: str = SYMBOL) -> List[Dict]:
    if MODE == "dry":
        return []
    c = get_client()
    return c.futures_get_open_orders(symbol=symbol)


def get_ticker(symbol: str = SYMBOL) -> Dict:
    if MODE == "dry":
        return {"dry": True, "symbol": symbol, "price": "44000"}
    c = get_client()
    return c.futures_symbol_ticker(symbol=symbol)


# ─── WRITE operations (BINANCE_WRITE_CONFIRM=yes gerekir) ───

def place_market_order(symbol: str, side: str, quantity: float) -> Dict:
    """side: BUY | SELL"""
    if MODE == "dry":
        return {"dry": True, "mock": "market", "symbol": symbol,
                "side": side, "qty": quantity}
    _confirm_live_write()
    c = get_client()
    return c.futures_create_order(symbol=symbol, side=side,
                                   type="MARKET", quantity=quantity)


def place_limit_order(symbol: str, side: str, quantity: float, price: float,
                       post_only: bool = False) -> Dict:
    if MODE == "dry":
        return {"dry": True, "mock": "limit", "symbol": symbol, "side": side,
                "qty": quantity, "price": price, "post_only": post_only}
    _confirm_live_write()
    c = get_client()
    tif = "GTX" if post_only else "GTC"  # GTX = post-only Binance Futures
    return c.futures_create_order(symbol=symbol, side=side, type="LIMIT",
                                   quantity=quantity, price=price, timeInForce=tif)


def place_stop_market(symbol: str, side: str, quantity: float, stop_price: float) -> Dict:
    if MODE == "dry":
        return {"dry": True, "mock": "stop_market", "symbol": symbol,
                "side": side, "qty": quantity, "stopPrice": stop_price}
    _confirm_live_write()
    c = get_client()
    return c.futures_create_order(symbol=symbol, side=side, type="STOP_MARKET",
                                   quantity=quantity, stopPrice=stop_price)


def cancel_order(symbol: str, order_id: int) -> Dict:
    if MODE == "dry":
        return {"dry": True, "mock": "cancel", "order_id": order_id}
    _confirm_live_write()
    c = get_client()
    return c.futures_cancel_order(symbol=symbol, orderId=order_id)


def cancel_all(symbol: str) -> Dict:
    if MODE == "dry":
        return {"dry": True, "mock": "cancel_all", "symbol": symbol}
    _confirm_live_write()
    c = get_client()
    return c.futures_cancel_all_open_orders(symbol=symbol)


# ─── CLI ───
if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print(f"Kullanim: python binance_executor.py <command>")
        print(f"MODE: {MODE}  API: {API_URL}")
        print("Commands: ping | account | positions | orders | ticker | smoke_test")
        sys.exit(1)

    cmd = sys.argv[1]
    print(f"=== {cmd.upper()} (MODE={MODE}) ===")

    commands = {
        "ping": ping, "account": get_account, "positions": get_positions,
        "orders": get_open_orders, "ticker": get_ticker,
    }

    if cmd in commands:
        print(json.dumps(commands[cmd](), indent=2))
    elif cmd == "smoke_test":
        for name, fn in commands.items():
            print(f"\n--- {name} ---")
            print(json.dumps(fn(), indent=2))
        print("\n=== SMOKE PASSED ===")
    else:
        print(f"Bilinmeyen komut: {cmd}")
        sys.exit(1)
