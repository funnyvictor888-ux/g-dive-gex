#!/usr/bin/env python3
"""
slip_audit.py — C4 cikis kaymasi denetimi (SALT OKUNUR, hicbir seye yazmaz)

Soru: 5 dk cron stop gecikmesi + slippage + fee, planlanan riske gore ne kadar asim yaratiyor?

Calistirma (Hetzner):
  cd /root/g-dive-gex
  eval "$(grep -hE '^[[:space:]]*export[[:space:]]+SUPABASE' *.sh)"
  python3 slip_audit.py            # analiz
  python3 slip_audit.py --schema   # sadece kolonlari + 3 ornek satir goster

Iki olcum:
  A) FIYAT bazli (sadece STOP cikislari): exit fiyati stop seviyesinin ne kadar otesinde?
     ATR birimi ve stop mesafesine orani. Sizing/fee'den bagimsiz -> en temiz metrik.
  B) DOLAR bazli (tum zararli STOP/TRAIL): gerceklesen kayip / planlanan risk ($400 x EC).
     Sadece EC: notu olan trade'ler (ec_mult oncesi sizing farkli olabilir -> ayri raporlanir).
"""
import json, os, re, sys, statistics as st, urllib.request

TABLE = "trades"

def env(*must):
    for k, v in os.environ.items():
        if k.startswith("SUPABASE") and all(m in k for m in must) and v:
            return v
    return None

URL = env("URL")
KEY = env("SERVICE") or env("SECRET") or env("KEY")
if not URL or not KEY:
    sys.exit("SUPABASE env yok. Once: eval \"$(grep -hE '^[[:space:]]*export[[:space:]]+SUPABASE' *.sh)\"")

def get(path):
    req = urllib.request.Request(f"{URL.rstrip('/')}/rest/v1/{path}",
                                 headers={"apikey": KEY, "Authorization": f"Bearer {KEY}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())

rows = get(f"{TABLE}?select=*&limit=2000")
if not rows:
    sys.exit("trades bos")
cols = list(rows[0].keys())

if "--schema" in sys.argv:
    print("KOLONLAR:", cols)
    for r in rows[-3:]:
        print(json.dumps(r, default=str)[:600])
    sys.exit(0)

def pick(*cands):
    for c in cands:
        if c in cols:
            return c
    return None

C = dict(
    id=pick("trade_id", "id"),
    dir=pick("dir", "direction"),
    entry=pick("entry", "entry_price"),
    exit=pick("exit", "exit_price", "close_price"),
    stop=pick("stop", "stop_price", "sl", "initial_stop"),
    pnl=pick("pnl", "pnl_usd", "realized_pnl", "profit"),
    reason=pick("exit_reason", "reason", "close_reason", "result", "status"),
    notes=pick("notes", "note"),
    date=pick("date", "entry_date", "created_at"),
)
print("Kolon eslesmesi:", C)
missing = [k for k in ("dir", "exit", "pnl", "reason", "notes") if not C[k]]
if missing:
    sys.exit(f"Eslesmeyen kolon(lar): {missing} -> --schema ile bak, pick() listesine ekle")

def num(x):
    try: return float(x)
    except (TypeError, ValueError): return None

def tag(notes, key):
    m = re.search(rf"{key}:\s*([0-9.]+)", notes or "")
    return float(m.group(1)) if m else None

def pct(xs, q):
    xs = sorted(xs); return xs[min(len(xs) - 1, int(q * len(xs)))]

def summary(name, xs, unit=""):
    if not xs:
        print(f"  {name}: veri yok"); return
    print(f"  {name}: n={len(xs)}  ort={st.mean(xs):+.3f}{unit}  medyan={st.median(xs):+.3f}{unit}"
          f"  p90={pct(xs, .9):+.3f}{unit}  max={max(xs):+.3f}{unit}")

LEV = 2.0   # pnl = size x fiyat farki x 2 (#54 ile dogrulandi: 0.0709*1421*2=201.5 vs -207.5)

def exit_info(notes):
    """notes: '... |TRAIL_STOP trough=47156 trail=48570' -> ('TRAIL_STOP', 48570)"""
    m = re.search(r"\|\s*([A-Z_]+)", notes or "")
    reason = m.group(1) if m else "?"
    t = re.search(r"trail=([0-9.]+)", notes or "")
    return reason, (float(t.group(1)) if t else None)

closed = []
for r in rows:
    notes = r.get(C["notes"]) or ""
    if "PARTIAL" in notes.upper() or "BACKFILL" in notes.upper():
        continue
    if str(r.get("status")).upper() != "CLOSED" or num(r.get(C["exit"])) is None or num(r.get(C["pnl"])) is None:
        continue
    closed.append(r)

from collections import Counter
print(f"\nKapali (PARTIAL/BACKFILL haric): {len(closed)}")
print("Cikis tipleri (notes'tan):", dict(Counter(exit_info(r.get(C['notes']))[0] for r in closed)))

res = {}   # reason -> list of dicts
for r in closed:
    reason, trail = exit_info(r.get(C["notes"]))
    if "STOP" not in reason:
        continue
    d = str(r.get(C["dir"])).upper()
    e, x, s, size, pnl = (
        num(r.get(C["entry"])), num(r.get(C["exit"])), num(r.get(C["stop"])), num(r.get("size")), num(r.get(C["pnl"])))
    level = trail if ("TRAIL" in reason and trail) else s
    if None in (e, x, level):
        continue
    sgn = 1 if d.startswith("S") else -1            # SHORT: fiyat yukari = kotu
    over = (x - level) * sgn                        # + = tetik seviyesinin otesinde
    atr = tag(r.get(C["notes"]), "ATR")
    dist = abs(e - s) if s else None                # ORIJINAL stop mesafesi (risk birimi)
    fee = None
    if size and pnl is not None:
        gross = -(x - e) * sgn * size * LEV           # fiyattan beklenen pnl
        fee = gross - pnl                           # + = fee/funding/diger kesinti
        slip_usd = over * size * LEV
    else:
        slip_usd = None
    res.setdefault(reason, []).append(dict(id=r.get(C["id"]), date=str(r.get(C["date"]))[:10], d=d,
        level=level, x=x, over=over, atr=atr, dist=dist, slip_usd=slip_usd, fee=fee, pnl=pnl))

for reason, L in res.items():
    print(f"\n== {reason}  (n={len(L)}) — tetik seviyesi = {'trail=' if 'TRAIL' in reason else 'stop'} ==")
    summary("Asim $ (fiyat)", [t["over"] for t in L], "")
    summary("Asim / ATR", [t["over"] / t["atr"] for t in L if t["atr"]], " ATR")
    summary("Asim / orijinal stop mesafesi", [t["over"] / t["dist"] * 100 for t in L if t["dist"]], "%")
    summary("Asim USD (size x 2)", [t["slip_usd"] for t in L if t["slip_usd"] is not None], "$")
    summary("Fee/diger kesinti USD", [t["fee"] for t in L if t["fee"] is not None], "$")
    print("  En kotu 8:")
    for t in sorted(L, key=lambda z: -z["over"])[:8]:
        print(f"    #{t['id']} {t['date']} {t['d']:5} seviye={t['level']:,.0f} exit={t['x']:,.0f} "
              f"asim=${t['over']:+,.0f}" + (f" ({t['over']/t['atr']:+.2f} ATR)" if t['atr'] else "")
              + (f" usd={t['slip_usd']:+.0f}" if t['slip_usd'] is not None else "")
              + f" pnl={t['pnl']:+.0f}")

allL = [t for L in res.values() for t in L]
if allL:
    tot_slip = sum(t["slip_usd"] or 0 for t in allL)
    tot_fee = sum(t["fee"] or 0 for t in allL)
    print(f"\nTOPLAM (tum STOP/TRAIL cikislari, n={len(allL)}): kayma ${tot_slip:+,.0f}  fee/diger ${tot_fee:+,.0f}")

print("""
KARAR ESIGI (asim / orijinal stop mesafesi):
  ort < %5 VE p90 < %15   -> konu kapali, dokunma
  p90 > %15               -> stop'u Deribit'e gercek stop-market emri olarak koy
  TRAIL kotu, STOP iyi    -> trail cron gecikmesi; trail'i de borsaya tasi
Not: n<15 -> sadece yon, hukum degil.""")
