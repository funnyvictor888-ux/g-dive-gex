#!/usr/bin/env python3
"""
test_bridge.py — exec_bridge senaryo testleri (DRY, ag yok, Supabase yok, emir yok)
Calistirma: python3 test_bridge.py  -> sonda "HEPSI GECTI" yoksa cron'a ALMA
"""
import importlib, io, json, os, shutil, sys, tempfile
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(f"  [{'OK ' if cond else 'FAIL'}] {name} {extra if not cond else ''}")


T57 = {"trade_id": "1797329416703", "dir": "SHORT", "entry": 44972.04, "stop": 46499, "tp": 38863,
       "size": 0.1309, "notes": "C4_Aggressive SHORT ATR:1018 RR:4.0 EC:1.00", "date": "2026-12-15 10:10"}


def fresh(**env):
    d = tempfile.mkdtemp(prefix="bridge_t_")
    for k in [k for k in os.environ if k.startswith(("BRIDGE_", "DERIBIT_", "BINANCE_"))]:
        del os.environ[k]
    os.environ.update({"BRIDGE_MODE": "dry", "BRIDGE_STATE_DIR": d, **env})
    for m in ("exec_bridge", "deribit_executor", "binance_executor", "order_sizer"):
        sys.modules.pop(m, None)
    with redirect_stdout(io.StringIO()):
        b = importlib.import_module("exec_bridge")
    return b, d


def tick(b, trades):
    b.fetch_open_trades = lambda: [dict(t) for t in trades]
    with redirect_stdout(io.StringIO()):
        b.run_once()
    return b.load_state()


def events(d, ev=None):
    try:
        rows = [json.loads(l) for l in open(os.path.join(d, "bridge_log.jsonl"))]
    except FileNotFoundError:
        return []
    return [r for r in rows if ev is None or r["event"] == ev]


dirs = []
print("== 1) bos -> hicbir sey ==")
b, d = fresh(); dirs.append(d)
st = tick(b, [])
check("emir yok", not events(d, "ORDER") and st["sim_pos"] == "0" and st["stop"] is None)

print("== 2) yeni SHORT #57 -> giris + stop ==")
st = tick(b, [T57])
o = events(d, "ORDER")
check("tek SELL emri 0.2618 (size x 2)", len(o) == 1 and o[0]["side"] == "SELL" and o[0]["qty"] == "0.2618" and o[0]["reduce_only"] is False, o)
check("sim_pos -0.2618", st["sim_pos"] == "-0.2618", st["sim_pos"])
check("stop BUY 0.2618 @46499", st["stop"] and st["stop"]["side"] == "BUY" and st["stop"]["qty"] == "0.2618" and st["stop"]["trigger"] == "46499", st["stop"])
nt = events(d, "NEW_TRADE")[0]["plan"]
check("plan riski ~$400", abs(nt["risk_order"] / 400 - 1) < 0.05, nt)

print("== 3) ayni durum tekrar -> emir yok, stop yeniden konmaz ==")
st = tick(b, [T57])
check("ek emir yok", len(events(d, "ORDER")) == 1)
check("stop yeniden konmadi", len(events(d, "STOP_PLACE")) == 1)

print("== 4) PARTIAL (paper size 0.1309 -> 0.0877) -> reduce_only BUY ==")
st = tick(b, [{**T57, "size": 0.0877}])
o = events(d, "ORDER")[-1]
check("BUY 0.0864 reduce_only", o["side"] == "BUY" and o["qty"] == "0.0864" and o["reduce_only"] is True, o)
check("stop miktari 0.1754'e guncellendi + eski iptal", st["stop"]["qty"] == "0.1754" and len(events(d, "STOP_CANCEL")) == 1, st["stop"])

print("== 5) paper kapandi -> pozisyon sifir, stop iptal ==")
st = tick(b, [])
o = events(d, "ORDER")[-1]
check("BUY 0.1754 reduce_only", o["side"] == "BUY" and o["qty"] == "0.1754" and o["reduce_only"] is True, o)
check("sim_pos 0, stop None, known bos", st["sim_pos"] == "0" and st["stop"] is None and not st["known"], st)

print("== 6) UYUSMAZLIK (borsa < hedef, yeni trade yok) -> HALT, emir yok ==")
b, d = fresh(); dirs.append(d)
tick(b, [T57])
st = b.load_state(); st["sim_pos"] = "-0.1"; b.save_state(st)
n0 = len(events(d, "ORDER"))
tick(b, [T57])
check("HALT dosyasi olustu", os.path.exists(os.path.join(d, "BRIDGE_HALT")))
check("kovalamadi (ek emir yok)", len(events(d, "ORDER")) == n0)
print("== 7) HALT varken -> emir yok ==")
tick(b, [])
check("halt'ta kapanis emri bile yok (manuel)", len(events(d, "ORDER")) == n0)

print("== 8) EC yok -> SKIP, hedefe girmez ==")
b, d = fresh(); dirs.append(d)
st = tick(b, [{**T57, "notes": "C4 SHORT"}])
check("skipped + emir yok", "1797329416703" in st["skipped"] and not events(d, "ORDER"))

print("== 9) YON DEGISIMI -> HALT ==")
b, d = fresh(); dirs.append(d)
st = b.load_state(); st["sim_pos"] = "0.1"; b.save_state(st)
tick(b, [T57])
check("halt + emir yok", os.path.exists(os.path.join(d, "BRIDGE_HALT")) and not events(d, "ORDER"))

print("== 10) MAX_QTY tavani -> HALT ==")
b, d = fresh(BRIDGE_MAX_QTY="0.1"); dirs.append(d)
tick(b, [T57])
check("halt + emir yok", os.path.exists(os.path.join(d, "BRIDGE_HALT")) and not events(d, "ORDER"))

print("== 11) SCALE 500/13400 (Binance kucuk sermaye) ==")
b, d = fresh(BRIDGE_VENUE="binance", BRIDGE_SCALE=str(500 / 13400)); dirs.append(d)
st = tick(b, [T57])
o = events(d, "ORDER")
check("SELL 0.009 (0.1309x2x0.0373 -> 0.001 adim)", o and o[0]["qty"] == "0.009", o)
check("stop BUY 0.009 @46499", st["stop"] and st["stop"]["qty"] == "0.009")

print("== 12) PYRAMID: ikinci SHORT ayni yon -> ekleme serbest, en genis stop ==")
b, d = fresh(); dirs.append(d)
tick(b, [T57])
T58 = {**T57, "trade_id": "1797400000000", "entry": 43000.0, "stop": 44500, "size": 0.0667, "notes": "C4 EC:0.50 PYRAMID"}
st = tick(b, [T57, T58])
o = events(d, "ORDER")[-1]
check("2 emir (giris + pyramid)", len(events(d, "ORDER")) == 2)
check("ek SELL (pyramid) reduce_only degil", o["side"] == "SELL" and o["reduce_only"] is False, o)
check("pyramid: stop en genis seviye 46499, miktar toplam", st["stop"]["trigger"] == "46499" and st["stop"]["qty"] == "0.3952", st["stop"])

print("== 13) yeni trade + borsa hatasi bilinmiyor -> HALT ==")
b, d = fresh(); dirs.append(d)
b.market = lambda *a, **k: {"ok": False, "unknown": True, "error": "timeout", "data": None}
tick(b, [T57])
check("unknown -> HALT", os.path.exists(os.path.join(d, "BRIDGE_HALT")))

print("== 14) dry modda executor'lar kesin dry ==")
b, d = fresh(DERIBIT_MODE="testnet"); dirs.append(d)
check("DERIBIT_MODE dry'a zorlandi", b.EX.MODE == "dry")

for x in dirs:
    shutil.rmtree(x, ignore_errors=True)
print(f"\n{len(PASS)} gecti, {len(FAIL)} basarisiz")
print("HEPSI GECTI" if not FAIL else "BASARISIZ: " + ", ".join(FAIL))
sys.exit(1 if FAIL else 0)
