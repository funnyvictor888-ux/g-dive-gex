#!/usr/bin/env python3
"""
binance_executor.py — Binance USDT-M Futures (BTCUSDT) istemcisi, v2 (16 Ara 2026)

v1'e gore duzeltmeler:
  1) TESTNET modu eklendi. v1'de BINANCE_API_URL hic kullanilmiyordu; Client() her zaman MAINNET'e gidiyordu.
     v2 kutuphanesiz (urllib + HMAC), base URL mod'dan turetilir, env override tutarlilik kontrollu.
  2) Stop'lar ALGO ORDER ile (POST /fapi/v1/algoOrder). Binance Aralik 2025'ten beri STOP_MARKET /
     TRAILING_STOP_MARKET'i /fapi/v1/order'da kabul etmiyor (hata -4120). v1'in place_stop_market'i calismazdi.
  3) Tum cikis emirleri reduceOnly=true (pozisyon kapaliyken stop TERS pozisyon acamaz).
  4) setup_symbol(): kaldirac + ISOLATED margin + one-way mod kontrolu (hedge modda reduceOnly yasak).
  5) Idempotency: her emir client id tasir; ag hatasinda sonuc {"unknown": True} -> cagiran query_* ile kontrol eder,
     KOR TEKRAR YOK.
  6) Tek tip donus: {"ok": bool, "data": ..., "error": str|None, "code": int|None, "unknown": bool}
  7) Miktar/fiyat string olarak gonderilir (float artefakti yok). Miktar hesabi BURADA YOK -> order_sizer.plan_order().

MODE (env BINANCE_MODE): dry (varsayilan) | testnet | live
LIVE yazma ek olarak BINANCE_WRITE_CONFIRM=yes ister.
CLI: python3 binance_executor.py <ping|account|positions|orders|algo_orders|filters|mode|setup|smoke_test>
"""
import hashlib, hmac, json, os, socket, sys, time, urllib.error, urllib.parse, urllib.request

MODE = os.environ.get("BINANCE_MODE", "dry").lower()
SYMBOL = "BTCUSDT"
BASES = {"testnet": "https://demo-fapi.binance.com", "live": "https://fapi.binance.com"}  # testnet: Binance docs (demo-fapi)
_TEST_MARKERS = ("demo-fapi", "testnet")
if MODE not in ("dry", "testnet", "live"):
    raise SystemExit(f"[FATAL] BINANCE_MODE gecersiz: {MODE} (dry/testnet/live)")
BASE = os.environ.get("BINANCE_API_URL") or BASES.get(MODE, "")
BASE = BASE.rstrip("/").removesuffix("/fapi")
if MODE == "live" and any(m in BASE for m in _TEST_MARKERS):
    raise SystemExit(f"[FATAL] MODE=live ama URL testnet: {BASE}")
if MODE == "testnet" and not any(m in BASE for m in _TEST_MARKERS):
    raise SystemExit(f"[FATAL] MODE=testnet ama URL testnet degil: {BASE}")
KEY = os.environ.get("BINANCE_API_KEY", "")
SECRET = os.environ.get("BINANCE_API_SECRET", "")
RECV_WINDOW = 5000
TIMEOUT = 10


def _res(ok, data=None, error=None, code=None, unknown=False):
    return {"ok": ok, "data": data, "error": error, "code": code, "unknown": unknown}


def sign(query: str, secret: str) -> str:
    return hmac.new(secret.encode(), query.encode(), hashlib.sha256).hexdigest()


def _request(method, path, params=None, signed=False, write=False):
    params = {k: v for k, v in (params or {}).items() if v is not None}
    if MODE == "dry":
        print(f"[DRY {method} {path}] {params}")
        return _res(True, {"dry": True, "method": method, "path": path, "params": params})
    if write and MODE == "live" and os.environ.get("BINANCE_WRITE_CONFIRM") != "yes":
        return _res(False, error="LIVE write blocked: BINANCE_WRITE_CONFIRM=yes gerekli")
    headers = {}
    if signed:
        if not KEY or not SECRET:
            return _res(False, error="BINANCE_API_KEY/SECRET env yok")
        params["recvWindow"] = RECV_WINDOW
        params["timestamp"] = int(time.time() * 1000)
        q = urllib.parse.urlencode(params)
        q += "&signature=" + sign(q, SECRET)
        headers["X-MBX-APIKEY"] = KEY
    else:
        q = urllib.parse.urlencode(params)
    url = f"{BASE}{path}"
    body = None
    if method == "GET" or method == "DELETE":
        url += ("?" + q) if q else ""
    else:
        body = q.encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        raw = urllib.request.urlopen(req, timeout=TIMEOUT).read()
        return _res(True, json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        txt = e.read().decode(errors="replace")[:400]
        try:
            j = json.loads(txt); return _res(False, error=j.get("msg", txt), code=j.get("code"))
        except Exception:
            # 5xx: Binance dokumani -> islem sonucu BILINMIYOR olabilir
            return _res(False, error=f"HTTP {e.code}: {txt}", code=e.code, unknown=(e.code >= 500))
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as e:
        # emir borsaya ulasmis olabilir -> cagiran query_* ile dogrulamali
        return _res(False, error=f"ag hatasi: {e}", unknown=write)


# ---------------- READ ----------------
def ping():            return _request("GET", "/fapi/v1/time")
def get_account():     return _request("GET", "/fapi/v2/account", signed=True)
def get_open_orders(): return _request("GET", "/fapi/v1/openOrders", {"symbol": SYMBOL}, signed=True)
def get_open_algo_orders(): return _request("GET", "/fapi/v1/openAlgoOrders", {"symbol": SYMBOL}, signed=True)
def get_position_mode(): return _request("GET", "/fapi/v1/positionSide/dual", signed=True)


def get_positions():
    r = _request("GET", "/fapi/v2/positionRisk", {"symbol": SYMBOL}, signed=True)
    if r["ok"] and isinstance(r["data"], list):
        r["data"] = [p for p in r["data"] if float(p.get("positionAmt", 0)) != 0]
    return r


def get_filters():
    """stepSize/minQty/minNotional/tickSize -> order_sizer.plan_order(filters=...)"""
    r = _request("GET", "/fapi/v1/exchangeInfo")
    if not r["ok"] or (r["data"] or {}).get("dry"):
        return r
    s = next(x for x in r["data"]["symbols"] if x["symbol"] == SYMBOL)
    f = {x["filterType"]: x for x in s["filters"]}
    return _res(True, {"step": f["MARKET_LOT_SIZE"]["stepSize"], "min_qty": f["MARKET_LOT_SIZE"]["minQty"],
                       "min_notional": f["MIN_NOTIONAL"]["notional"], "tick": f["PRICE_FILTER"]["tickSize"]})


def query_order(client_id):
    return _request("GET", "/fapi/v1/order", {"symbol": SYMBOL, "origClientOrderId": client_id}, signed=True)


def query_algo(client_algo_id):
    return _request("GET", "/fapi/v1/algoOrder", {"clientAlgoId": client_algo_id}, signed=True)


# ---------------- SETUP ----------------
def setup_symbol(leverage: int):
    """Her canli/testnet oturum basinda BIR KEZ. Basarisizsa emir gonderme."""
    out = {}
    pm = get_position_mode()
    if pm["ok"] and not (pm["data"] or {}).get("dry") and pm["data"].get("dualSidePosition"):
        return _res(False, error="HEDGE MODE acik — one-way'e cevir (reduceOnly hedge modda yasak)")
    out["position_mode"] = pm
    out["leverage"] = _request("POST", "/fapi/v1/leverage", {"symbol": SYMBOL, "leverage": int(leverage)},
                               signed=True, write=True)
    mt = _request("POST", "/fapi/v1/marginType", {"symbol": SYMBOL, "marginType": "ISOLATED"},
                  signed=True, write=True)
    if not mt["ok"] and mt["code"] == -4046:          # "No need to change margin type" = zaten ISOLATED
        mt = _res(True, {"already": "ISOLATED"})
    out["margin_type"] = mt
    ok = all(v["ok"] for v in out.values())
    return _res(ok, out, None if ok else "setup adimlarindan biri basarisiz")


# ---------------- WRITE ----------------
def place_market_order(side, qty: str, client_id: str, reduce_only=False):
    """qty: order_sizer'dan gelen STRING. client_id: ^[.A-Z:/a-z0-9_-]{1,36}$"""
    return _request("POST", "/fapi/v1/order",
                    {"symbol": SYMBOL, "side": side, "type": "MARKET", "quantity": qty,
                     "reduceOnly": "true" if reduce_only else None, "newClientOrderId": client_id,
                     "newOrderRespType": "RESULT"}, signed=True, write=True)


def place_stop_market(side, qty: str, trigger: str, client_id: str, working_type="MARK_PRICE"):
    """Algo (conditional) STOP_MARKET, reduceOnly ZORUNLU."""
    return _request("POST", "/fapi/v1/algoOrder",
                    {"algoType": "CONDITIONAL", "symbol": SYMBOL, "side": side, "type": "STOP_MARKET",
                     "quantity": qty, "triggerPrice": trigger, "reduceOnly": "true",
                     "workingType": working_type, "priceProtect": "true", "clientAlgoId": client_id},
                    signed=True, write=True)


def place_trailing_stop(side, qty: str, callback_pct: float, activate_price: str, client_id: str,
                        working_type="MARK_PRICE"):
    """C4 trail: TRAIL_PCT=0.03 -> callback_pct=3.0 ; activate_price=entry (paper: trough<entry olunca aktif)."""
    if not (0.1 <= callback_pct <= 20):
        return _res(False, error=f"callbackRate {callback_pct} 0.1-20 disinda")
    return _request("POST", "/fapi/v1/algoOrder",
                    {"algoType": "CONDITIONAL", "symbol": SYMBOL, "side": side, "type": "TRAILING_STOP_MARKET",
                     "quantity": qty, "callbackRate": callback_pct, "activatePrice": activate_price,
                     "reduceOnly": "true", "workingType": working_type, "clientAlgoId": client_id},
                    signed=True, write=True)


def cancel_algo(client_algo_id):
    return _request("DELETE", "/fapi/v1/algoOrder", {"clientAlgoId": client_algo_id}, signed=True, write=True)


def cancel_all():
    a = _request("DELETE", "/fapi/v1/allOpenOrders", {"symbol": SYMBOL}, signed=True, write=True)
    b = _request("DELETE", "/fapi/v1/algoOpenOrders", {"symbol": SYMBOL}, signed=True, write=True)
    return _res(a["ok"] and b["ok"], {"orders": a, "algo": b})


# ---------------- smoke (testnet only) ----------------
def smoke_test():
    """Testnet: filtre oku -> setup(2x) -> uzak LIMIT (dolmaz) + iptal -> uzak reduceOnly algo stop ac/iptal.
    Pozisyon ACMAZ."""
    if MODE != "testnet":
        print("[SMOKE] sadece MODE=testnet"); return False
    steps = []
    steps.append(("ping", ping()))
    steps.append(("filters", get_filters()))
    steps.append(("setup 2x isolated", setup_symbol(2)))
    t = _request("GET", "/fapi/v1/ticker/price", {"symbol": SYMBOL})
    px = float(t["data"]["price"]) if t["ok"] else None
    steps.append(("ticker", t))
    if px:
        cid = f"smk-{int(time.time())}"
        lim = round(px * 0.5, 1)
        steps.append(("limit buy @%50 GTX", _request("POST", "/fapi/v1/order",
                      {"symbol": SYMBOL, "side": "BUY", "type": "LIMIT", "timeInForce": "GTX",
                       "quantity": "0.002", "price": f"{lim:.1f}", "newClientOrderId": cid}, signed=True, write=True)))
        steps.append(("query limit", query_order(cid)))
        steps.append(("cancel limit", _request("DELETE", "/fapi/v1/order",
                      {"symbol": SYMBOL, "origClientOrderId": cid}, signed=True, write=True)))
        aid = f"smka-{int(time.time())}"
        steps.append(("algo stop reduceOnly @%150", place_stop_market("BUY", "0.002", f"{px*1.5:.1f}", aid)))
        steps.append(("query algo", query_algo(aid)))
        steps.append(("cancel algo", cancel_algo(aid)))
    allok = True
    for name, r in steps:
        allok &= bool(r.get("ok"))
        print(f"  [{'OK ' if r.get('ok') else 'ERR'}] {name}: {r.get('error') or ''} "
              f"{json.dumps(r.get('data'), default=str)[:160]}")
    print("=== SMOKE " + ("GECTI ===" if allok else "BASARISIZ ==="))
    return allok


if __name__ == "__main__":
    print(f"[binance_executor v2] MODE={MODE} BASE={BASE or '(dry)'}")
    cmds = {"ping": ping, "account": get_account, "positions": get_positions, "orders": get_open_orders,
            "algo_orders": get_open_algo_orders, "filters": get_filters, "mode": get_position_mode,
            "setup": lambda: setup_symbol(2), "smoke_test": smoke_test}
    if len(sys.argv) < 2 or sys.argv[1] not in cmds:
        print("Kullanim: " + " | ".join(cmds)); sys.exit(1)
    r = cmds[sys.argv[1]]()
    if isinstance(r, dict):
        print(json.dumps(r, indent=2, default=str)[:4000])
