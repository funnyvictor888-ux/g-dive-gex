#!/usr/bin/env python3
"""
test_executors.py — executor v2 + order_sizer CEVRIMDISI testleri (ag yok, anahtar yok, emir yok)
Calistirma: python3 test_executors.py   -> sonda "HEPSI GECTI" yoksa DEPLOY ETME
"""
import importlib, io, os, subprocess, sys, urllib.error, urllib.request
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
PASS, FAIL = [], []


def check(name, cond):
    (PASS if cond else FAIL).append(name)
    print(f"  [{'OK ' if cond else 'FAIL'}] {name}")


def load(mod, **env):
    for k in [k for k in os.environ if k.startswith(("BINANCE_", "DERIBIT_"))]:
        del os.environ[k]
    os.environ.update(env)
    sys.modules.pop(mod, None)
    with redirect_stdout(io.StringIO()):
        return importlib.import_module(mod)


def exits(mod, **env):
    e = {k: v for k, v in os.environ.items() if not k.startswith(("BINANCE_", "DERIBIT_"))}
    e.update(env)
    r = subprocess.run([sys.executable, "-c", f"import {mod}"], cwd=HERE, env=e, capture_output=True, text=True)
    return r.returncode != 0 and "FATAL" in (r.stdout + r.stderr)


print("== order_sizer ==")
r = subprocess.run([sys.executable, os.path.join(HERE, "order_sizer.py")], capture_output=True, text=True)
check("order_sizer birim testleri", r.returncode == 0 and "GECTI" in r.stdout)

print("== binance: mod/URL korumalari ==")
check("live + demo-fapi URL -> FATAL", exits("binance_executor", BINANCE_MODE="live", BINANCE_API_URL="https://demo-fapi.binance.com"))
check("testnet + mainnet URL -> FATAL", exits("binance_executor", BINANCE_MODE="testnet", BINANCE_API_URL="https://fapi.binance.com"))
check("gecersiz mod -> FATAL", exits("binance_executor", BINANCE_MODE="prod"))
b = load("binance_executor", BINANCE_MODE="testnet")
check("testnet varsayilan base demo-fapi", b.BASE == "https://demo-fapi.binance.com")
b = load("binance_executor", BINANCE_MODE="live")
check("live varsayilan base fapi", b.BASE == "https://fapi.binance.com")

print("== binance: HMAC imza (Binance dokuman ornegi) ==")
q = "symbol=LTCBTC&side=BUY&type=LIMIT&timeInForce=GTC&quantity=1&price=0.1&recvWindow=5000&timestamp=1499827319559"
sec = "NhqPtmdSJYdKjVHjA7PZj4Mge3R5YNiP1e3UZjInClVN65XAbvqqM6A7H5fATj0j"
check("imza = c8db5682...6b71", b.sign(q, sec) == "c8db56825ae71d6d79447849e617115f4a920fa2acdcab2b053c4b2838bd6b71")

print("== binance: dry emir parametreleri ==")
b = load("binance_executor", BINANCE_MODE="dry")
with redirect_stdout(io.StringIO()):
    s = b.place_stop_market("BUY", "0.141", "48584.3", "c4-54-stop")
    t = b.place_trailing_stop("BUY", "0.141", 3.0, "47174.6", "c4-54-trail")
    m = b.place_market_order("SELL", "0.141", "c4-54-open")
    bad = b.place_trailing_stop("BUY", "0.141", 25, "1", "x")
check("stop -> /fapi/v1/algoOrder", s["data"]["path"] == "/fapi/v1/algoOrder")
check("stop algoType CONDITIONAL + STOP_MARKET", s["data"]["params"]["algoType"] == "CONDITIONAL" and s["data"]["params"]["type"] == "STOP_MARKET")
check("stop reduceOnly=true", s["data"]["params"]["reduceOnly"] == "true")
check("stop triggerPrice string", s["data"]["params"]["triggerPrice"] == "48584.3")
check("trailing reduceOnly + callbackRate 3", t["data"]["params"]["reduceOnly"] == "true" and t["data"]["params"]["callbackRate"] == 3.0)
check("callbackRate 25 reddedilir", bad["ok"] is False)
check("market newClientOrderId var, reduceOnly yok (acilis)", m["data"]["params"]["newClientOrderId"] == "c4-54-open" and "reduceOnly" not in m["data"]["params"])

print("== binance: live yazma kilidi + ag hatasi ==")
calls = []
orig = urllib.request.urlopen
def boom(*a, **k):
    calls.append(1); raise urllib.error.URLError("simulated timeout")
urllib.request.urlopen = boom
try:
    b = load("binance_executor", BINANCE_MODE="live", BINANCE_API_KEY="k", BINANCE_API_SECRET="s")
    r = b.place_market_order("SELL", "0.141", "x")
    check("live WRITE_CONFIRM yok -> blok, ag cagrisi YOK", r["ok"] is False and "WRITE_CONFIRM" in r["error"] and not calls)
    b = load("binance_executor", BINANCE_MODE="testnet", BINANCE_API_KEY="k", BINANCE_API_SECRET="s")
    w = b.place_market_order("SELL", "0.141", "x")
    rd = b.get_positions()
    check("yazmada ag hatasi -> unknown=True", w["ok"] is False and w["unknown"] is True)
    check("okumada ag hatasi -> unknown=False", rd["ok"] is False and rd["unknown"] is False)
    b = load("binance_executor", BINANCE_MODE="testnet")
    check("anahtar yok -> hata, exception yok", b.get_account()["ok"] is False)
finally:
    urllib.request.urlopen = orig

print("== deribit ==")
check("deribit live + test URL -> FATAL", exits("deribit_executor", DERIBIT_MODE="live", DERIBIT_API_URL="https://test.deribit.com/api/v2"))
check("deribit testnet + live URL -> FATAL", exits("deribit_executor", DERIBIT_MODE="testnet", DERIBIT_API_URL="https://www.deribit.com/api/v2"))
d = load("deribit_executor", DERIBIT_MODE="dry")
with redirect_stdout(io.StringIO()):
    inv = d.place_market_order("buy", 10, "x", instrument="BTC-PERPETUAL")
    st = d.place_stop_market("buy", "0.1418", "48584", "c4-54-stop")
    tr = d.place_trailing_stop("buy", "0.1418", 1415, "c4-54-trail")
    pos = d.get_positions()
check("inverse BTC-PERPETUAL reddedilir", inv["ok"] is False and "INVERSE" in inv["error"])
check("varsayilan enstruman linear", st["data"]["params"]["instrument_name"] == "BTC_USDC-PERPETUAL")
check("stop reduce_only=True", st["data"]["params"]["reduce_only"] is True)
check("trailing type + offset + reduce_only", tr["data"]["params"]["type"] == "trailing_stop" and tr["data"]["params"]["trigger_offset"] == 1415 and tr["data"]["params"]["reduce_only"] is True)
check("pozisyon sorgusu currency=USDC", pos["data"]["params"]["currency"] == "USDC")
calls.clear()
urllib.request.urlopen = boom
try:
    d = load("deribit_executor", DERIBIT_MODE="live", DERIBIT_CLIENT_ID="i", DERIBIT_CLIENT_SECRET="s")
    r = d.place_stop_market("buy", "0.1", "50000", "x")
    check("deribit live WRITE_CONFIRM yok -> blok, ag YOK", r["ok"] is False and "WRITE_CONFIRM" in r["error"] and not calls)
    d = load("deribit_executor", DERIBIT_MODE="testnet", DERIBIT_CLIENT_ID="i", DERIBIT_CLIENT_SECRET="s")
    r = d.place_stop_market("buy", "0.1", "50000", "x")
    check("deribit auth/ag hatasi -> ok=False, exception yok", r["ok"] is False)
finally:
    urllib.request.urlopen = orig

print(f"\n{len(PASS)} gecti, {len(FAIL)} basarisiz")
print("HEPSI GECTI" if not FAIL else "BASARISIZ: " + ", ".join(FAIL))
sys.exit(1 if FAIL else 0)
