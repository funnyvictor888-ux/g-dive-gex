#!/usr/bin/env python3
"""
exec_bridge.py — paper C4 -> borsa kopru (16 Ara 2026). gdive_trader'a DOKUNMAZ, ayri cron.

YONTEM: hedef-pozisyon yansitma (event parse yok).
  Her tur: hedef = SUM( isaret x floor(size x lev x SCALE) ) acik paper trade'ler uzerinden
           gercek = borsadaki net pozisyon
           fark varsa duzelt — ama KURALLI:
             * BUYUTME sadece bu tur yeni trade acildiysa (giris). Baska durumda buyutme = UYUSMAZLIK -> HALT.
             * KUCULTME her zaman serbest, reduce_only (TRAIL/TP/DTE/PARTIAL/REGIME hepsi buradan gecer).
  Borsada tek reduce_only STOP: net pozisyon miktari; tek trade'de o trade'in stop'u, pyramid'de en genis stop (felaket korumasi;
  paper'in kendi cikislari 5dk cron'dan gelir, borsa stop'u kopru/cron cokerse veya fiyat stop'u gecerse calisir).
  Borsa stop'u paper'dan ONCE tetiklenirse: o trade'ler 'exchange_stopped' isaretlenir, YENIDEN ACILMAZ, Sev2.

MODLAR (env BRIDGE_MODE):
  dry  (varsayilan) — executor DRY modda, borsa pozisyonu state'te SIMULE edilir. API cagrisi yok.
  on               — executor'un kendi modu (DERIBIT_MODE=testnet / live) ile gercek emir.
VENUE (env BRIDGE_VENUE): deribit (varsayilan) | binance
SCALE (env BRIDGE_SCALE): canli sermaye / paper equity. testnet=1.0.
HALT: state/BRIDGE_HALT dosyasi varsa emir YOK (sadece okuma + log). Elle: rm state/BRIDGE_HALT (gerekceyle).

Cikti: state/bridge_state.json (atomik), state/bridge_log.jsonl (her aksiyon, paper vs fill).
Calistirma: python3 exec_bridge.py          (tek tur)
            python3 exec_bridge.py status   (state ozeti)
"""
import fcntl, json, os, sys, time, urllib.request
from datetime import datetime, timezone
from decimal import Decimal

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import order_sizer as OS

BRIDGE_MODE = os.environ.get("BRIDGE_MODE", "dry").lower()
VENUE = os.environ.get("BRIDGE_VENUE", "deribit").lower()
SCALE = float(os.environ.get("BRIDGE_SCALE", "1.0"))
LEV = float(os.environ.get("BRIDGE_LEV", "2"))
MAX_QTY_BTC = Decimal(os.environ.get("BRIDGE_MAX_QTY", "1.0"))     # mutlak tavan (testnet icin bile)
STATE_DIR = os.environ.get("BRIDGE_STATE_DIR", os.path.join(HERE, "state"))
STATE_F = os.path.join(STATE_DIR, "bridge_state.json")
LOG_F = os.path.join(STATE_DIR, "bridge_log.jsonl")
HALT_F = os.path.join(STATE_DIR, "BRIDGE_HALT")
LOCK_F = os.path.join(STATE_DIR, "bridge.lock")

if BRIDGE_MODE not in ("dry", "on"):
    raise SystemExit(f"[FATAL] BRIDGE_MODE gecersiz: {BRIDGE_MODE}")
if VENUE not in ("deribit", "binance"):
    raise SystemExit(f"[FATAL] BRIDGE_VENUE gecersiz: {VENUE}")
if BRIDGE_MODE == "dry":                      # dry'de executor da kesin dry
    os.environ["DERIBIT_MODE"] = "dry"; os.environ["BINANCE_MODE"] = "dry"

if VENUE == "deribit":
    import deribit_executor as EX
else:
    import binance_executor as EX

STEP = OS.VENUES[VENUE]["step"]


# ---------------- yardimcilar ----------------
def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def log(event, **kw):
    os.makedirs(STATE_DIR, exist_ok=True)
    rec = {"ts": now(), "mode": BRIDGE_MODE, "venue": VENUE, "event": event, **kw}
    with open(LOG_F, "a") as f:
        f.write(json.dumps(rec, default=str) + "\n")
    print(f"[BRIDGE] {event} " + json.dumps(kw, default=str)[:300])


def alert(sev, title, body):
    log("ALERT", sev=sev, title=title, body=body)
    if BRIDGE_MODE == "dry" and os.environ.get("BRIDGE_ALERT_IN_DRY") != "1":
        return
    try:
        from alert import send_alert
        send_alert(sev, f"[BRIDGE {VENUE}] {title}", body)
    except Exception as e:
        print(f"[BRIDGE] alert gonderilemedi: {e}")


def load_state():
    try:
        with open(STATE_F) as f:
            return json.load(f)
    except FileNotFoundError:
        return {"known": {}, "stopped": [], "skipped": [], "sim_pos": "0", "stop": None, "created": now()}


def save_state(st):
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = STATE_F + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=1, default=str)
    os.replace(tmp, STATE_F)


def halt(reason, st):
    os.makedirs(STATE_DIR, exist_ok=True)
    # 18 Ara fix: Idempotent — HALT_F zaten varsa alert yollama (spam onleme).
    already_halted = os.path.exists(HALT_F)
    with open(HALT_F, "w") as f:
        f.write(f"{now()} {reason}\n")
    log("HALT", reason=reason, retrigger=already_halted)
    if not already_halted:
        alert(1, "HALT - kopru durduruldu",
              f"Sebep: {reason}\n\nAksiyon: Sebebi incele, dogru ise 'rm state/BRIDGE_HALT' ile yeniden baslat.")


def fmtq(x):
    x = Decimal(x)
    return "0" if x == 0 else format(x.normalize(), "f")


def sgn(d):
    return Decimal(-1) if str(d).upper() == "SHORT" else Decimal(1)


# ---------------- veri kaynaklari (test icin degistirilebilir) ----------------
def fetch_open_trades():
    url = next((v for k, v in os.environ.items() if k.startswith("SUPABASE") and "URL" in k and v), None)
    key = next((v for k, v in os.environ.items() if k.startswith("SUPABASE") and ("SERVICE" in k or "SECRET" in k) and v), None) \
        or next((v for k, v in os.environ.items() if k.startswith("SUPABASE") and "KEY" in k and v), None)
    if not url or not key:
        raise RuntimeError("SUPABASE env yok")
    q = "trades?status=eq.OPEN&select=trade_id,dir,entry,stop,tp,size,notes,date&order=date.asc"
    req = urllib.request.Request(f"{url.rstrip('/')}/rest/v1/{q}", headers={"apikey": key, "Authorization": f"Bearer {key}"})
    return json.loads(urllib.request.urlopen(req, timeout=20).read())


def exchange_position(st):
    """Net pozisyon (BTC, isaretli). dry: simule. Hata -> None (tur iptal)."""
    if BRIDGE_MODE == "dry":
        return Decimal(st["sim_pos"]), None
    r = EX.get_positions()
    if not r["ok"]:
        return None, r
    if VENUE == "deribit":
        rows = [p for p in (r["data"] or []) if p.get("instrument_name") == OS.VENUES["deribit"]["instrument"]]
        # 18 Ara DOGRULANDI: Deribit linear'da 'size' = USDC contract sayisi (YANLIS).
        # Dogru BTC alani 'size_currency' (veya 'delta'). Kanit: size=-5840 contract = -0.1274 BTC.
        q = sum((Decimal(str(p.get("size_currency", p.get("delta", 0)))) for p in rows), Decimal(0))
    else:
        q = sum((Decimal(str(p.get("positionAmt", 0))) for p in (r["data"] or [])), Decimal(0))
    return q, r


# ---------------- emir sarmalayicilari ----------------
def market(side, qty, label, reduce_only):
    """side BUY/SELL, qty Decimal>0"""
    qs = format(qty.normalize(), "f")
    if VENUE == "deribit":
        r = EX.place_market_order(side.lower(), qs, label, reduce_only=reduce_only)
    else:
        r = EX.place_market_order(side.upper(), qs, label, reduce_only=reduce_only)
    return r


def place_stop(side, qty, trigger, label):
    qs = format(qty.normalize(), "f")
    if VENUE == "deribit":
        return EX.place_stop_market(side.lower(), qs, trigger, label)
    return EX.place_stop_market(side.upper(), qs, trigger, label)


def cancel_stop(stop):
    if not stop:
        return {"ok": True}
    if VENUE == "deribit":
        q = EX.query_by_label(stop["label"])
        oids = [o.get("order_id") for o in (q.get("data") or []) if isinstance(o, dict)
                and o.get("order_state") in ("open", "untriggered")]
        rs = [EX.cancel_order(o) for o in oids]
        return {"ok": all(x["ok"] for x in rs) if rs else q["ok"], "data": rs}
    return EX.cancel_algo(stop["label"])


def stop_still_live(stop):
    """Borsadaki stop hala bekliyor mu? (tetiklendiyse False). dry: True."""
    if BRIDGE_MODE == "dry" or not stop:
        return True
    if VENUE == "deribit":
        q = EX.query_by_label(stop["label"])
        if not q["ok"]:
            return True                       # bilinmiyor -> tetiklendi VARSAYMA
        return any(o.get("order_state") in ("open", "untriggered") for o in (q["data"] or []) if isinstance(o, dict))
    q = EX.query_algo(stop["label"])
    if not q["ok"]:
        return True
    return str((q["data"] or {}).get("algoStatus", "")).upper() in ("NEW", "WORKING", "")


# ---------------- ana tur ----------------
def run_once():
    os.makedirs(STATE_DIR, exist_ok=True)
    lockf = open(LOCK_F, "w")
    try:
        fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("[BRIDGE] baska tur calisiyor, cikis"); return
    st = load_state()
    halted = os.path.exists(HALT_F)

    try:
        trades = fetch_open_trades()
    except Exception as e:
        log("FETCH_ERR", error=str(e)); return

    filters = None
    if BRIDGE_MODE == "on":
        fr = EX.get_filters()
        if fr["ok"] and not (fr["data"] or {}).get("dry") and not (fr["data"] or {}).get("dry_run"):
            filters = {k: v for k, v in fr["data"].items() if k in ("step", "min_qty", "min_notional", "tick") and v is not None}

    # 1) yeni trade'ler -> sizer kontrolu (giris izni)
    new_ids = []
    for t in trades:
        tid = str(t["trade_id"])
        if tid in st["known"] or tid in st["skipped"] or tid in st["stopped"]:
            continue
        try:
            p = OS.plan_order(t, VENUE, LEV, filters=filters, scale=SCALE)
            st["known"][tid] = {"dir": t["dir"], "paper_entry": t["entry"], "stop": t["stop"],
                                "plan_qty": p["qty"], "risk_planned": p["risk_planned"],
                                "risk_order": p["risk_order"], "seen": now()}
            new_ids.append(tid)
            log("NEW_TRADE", trade_id=tid, plan=p)
        except OS.SizingError as e:
            st["skipped"].append(tid)
            log("SKIP_TRADE", trade_id=tid, reason=str(e))
            alert(3, "trade atlandi", f"#{tid}: {e}")

    # 2) hedef pozisyon
    open_ids = {str(t["trade_id"]) for t in trades}
    target = Decimal(0)
    for t in trades:
        tid = str(t["trade_id"])
        if tid in st["skipped"] or tid in st["stopped"] or tid not in st["known"]:
            continue
        target += sgn(t["dir"]) * OS.floor_to(float(t["size"]) * LEV * SCALE, STEP)
    # kapanmis paper trade'leri known'dan temizle
    for tid in list(st["known"]):
        if tid not in open_ids:
            log("PAPER_CLOSED", trade_id=tid, info=st["known"].pop(tid))
    st["stopped"] = [x for x in st["stopped"] if x in open_ids]

    actual, raw = exchange_position(st)
    if actual is None:
        log("POS_ERR", raw=raw); save_state(st); return
    if raw is not None:
        log("POS_RAW", actual=str(actual), raw=(raw.get("data") if isinstance(raw, dict) else raw))
    if abs(actual) > MAX_QTY_BTC or abs(target) > MAX_QTY_BTC:
        halt(f"MAX_QTY asildi: actual={actual} target={target} max={MAX_QTY_BTC}", st); save_state(st); return

    # 3) borsa stop'u paper'dan once tetiklendi mi?
    if actual == 0 and target != 0 and not new_ids and st.get("stop") and not stop_still_live(st["stop"]):
        for tid in open_ids & set(st["known"]):
            st["stopped"].append(tid)
        log("EXCHANGE_STOPPED", trades=sorted(open_ids & set(st["known"])), stop=st["stop"])
        alert(2, "borsa stop'u paper'dan once tetiklendi", f"trades={sorted(open_ids)} yeniden ACILMAYACAK")
        st["stop"] = None
        target = Decimal(0)

    delta = target - actual
    log("TICK", open=len(trades), target=str(target), actual=str(actual), delta=str(delta),
        halted=halted, new=new_ids)

    if halted:
        save_state(st); return

    # 4) duzeltme
    if abs(delta) >= STEP:
        reducing = (abs(target) < abs(actual)) and (target == 0 or (target > 0) == (actual > 0))
        flipping = actual != 0 and target != 0 and (target > 0) != (actual > 0)
        if flipping:
            halt(f"YON DEGISIMI: actual={actual} target={target} — manuel inceleme", st); save_state(st); return
        if not reducing and not new_ids:
            halt(f"UYUSMAZLIK: borsa {actual} < hedef {target}, yeni trade yok — kovalanmaz", st)
            save_state(st); return
        side = "BUY" if delta > 0 else "SELL"
        label = f"c4b-{'red' if reducing else 'add'}-{int(time.time())}"
        r = market(side, abs(delta), label, reduce_only=reducing)
        fill = None
        if isinstance(r.get("data"), dict):
            o = r["data"].get("order") or r["data"]
            fill = {"avg": o.get("average_price") or o.get("avgPrice"),
                    "filled": o.get("filled_amount") or o.get("executedQty"),
                    "fee": sum(float(x.get("fee", 0)) for x in (r["data"].get("trades") or []))}
        log("ORDER", side=side, qty=str(abs(delta)), reduce_only=reducing, label=label, ok=r["ok"],
            unknown=r.get("unknown"), error=r.get("error"), fill=fill,
            paper_entries={tid: st["known"][tid]["paper_entry"] for tid in new_ids})
        if not r["ok"]:
            if r.get("unknown"):
                halt(f"emir sonucu BILINMIYOR ({label}) — borsada kontrol et, kor tekrar yok", st)
            else:
                alert(2, "emir reddedildi", f"{label}: {r.get('error')}")
            save_state(st); return
        if BRIDGE_MODE == "dry":
            st["sim_pos"] = fmtq(actual + delta)
        actual = actual + delta

    # 5) stop senkronu: net pozisyon != 0 -> tek reduce_only stop, en siki stop seviyesi
    want = None
    if actual != 0:
        live = [t for t in trades if str(t["trade_id"]) in st["known"] and str(t["trade_id"]) not in st["stopped"]]
        if live:
            # Birden fazla acik trade (pyramid) varsa EN GENIS stop: borsa stop'u felaket korumasi;
            # tekil trade cikislari paper cron + reduce ile gelir. Tek trade'de (normal durum) = o trade'in stop'u.
            if actual < 0:
                trig = max(float(t["stop"]) for t in live); side = "BUY"
            else:
                trig = min(float(t["stop"]) for t in live); side = "SELL"
            tick = OS.VENUES[VENUE]["tick"]
            want = {"side": side, "qty": str(abs(actual)),
                    "trigger": format(OS.round_price(trig, tick, side).normalize(), "f")}
    cur = st.get("stop")
    same = cur and want and all(cur.get(k) == want[k] for k in ("side", "qty", "trigger"))
    if not same:
        if want:
            want["label"] = f"c4b-stop-{int(time.time())}"
            r = place_stop(want["side"], Decimal(want["qty"]), want["trigger"], want["label"])
            log("STOP_PLACE", want=want, ok=r["ok"], error=r.get("error"), unknown=r.get("unknown"))
            if not r["ok"]:
                alert(1, "STOP KONAMADI", f"{want} {r.get('error')} — pozisyon korumasiz")
                if r.get("unknown"):
                    halt("stop sonucu bilinmiyor", st)
                save_state(st); return
        if cur:
            rc = cancel_stop(cur)
            log("STOP_CANCEL", stop=cur, ok=rc.get("ok"))
        st["stop"] = want

    save_state(st)


def status():
    st = load_state()
    print(json.dumps({"mode": BRIDGE_MODE, "venue": VENUE, "scale": SCALE, "halted": os.path.exists(HALT_F),
                      "known": st["known"], "stopped": st["stopped"], "skipped": st["skipped"][-10:],
                      "sim_pos": st["sim_pos"], "stop": st["stop"]}, indent=1, default=str))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "status":
        status()
    else:
        run_once()
