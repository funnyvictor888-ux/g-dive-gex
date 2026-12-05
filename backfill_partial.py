#!/usr/bin/env python3
"""backfill_partial.py — 5 Ara 2026: geçmiş FRAC TP trade'lerinde kaybolan PnL'i geri yaz

Her '|NN%TP@X' notlu CLOSED trade için:
  - PARTIAL satırı  (trade_id = parent+1): kapanan yarı @X, pnl = (entry-X)*size*LEV (SHORT; brüt, maliyet hariç)
  - CORRECTION satırı (trade_id = parent+2): yalnız 'ters-TP' durumunda (SHORT: exit_price > X ve son çıkış TP)
    kalan yarı TP fiyatından değil X'ten çıkmış sayılır → fark eklenir
Orijinal satırlara DOKUNMAZ (denetlenebilir). İdempotent: 'PARTIAL of <id>' satırı varsa o trade atlanır.

Varsayılan DRY-RUN.  Yazmak için:  python3 backfill_partial.py --apply
Geri alma (gerekirse, Supabase SQL):  DELETE FROM trades WHERE notes LIKE 'PARTIAL of %' OR notes LIKE 'CORRECTION %';
"""
import os, re, sys, json, urllib.request

APPLY = "--apply" in sys.argv
LEV = 2
u = os.environ.get("SUPABASE_URL"); k = os.environ.get("SUPABASE_KEY")
if not (u and k): sys.exit("SUPABASE env yok.")
if "gigkmjutnucssgwcnegn" not in u: sys.exit(f"YANLIS PROJE: {u}")
H = {"apikey": k, "Authorization": f"Bearer {k}"}

def get(p):
    return json.loads(urllib.request.urlopen(urllib.request.Request(f"{u}/rest/v1/{p}", headers=H), timeout=15).read())
def post(row):
    r = urllib.request.Request(f"{u}/rest/v1/trades", data=json.dumps(row).encode(),
                               headers={**H, "Content-Type": "application/json", "Prefer": "return=minimal"}, method="POST")
    urllib.request.urlopen(r, timeout=15)

rows = get("trades?status=eq.CLOSED&select=*&order=id&limit=5000")
done = {m.group(1) for x in rows for m in [re.match(r"PARTIAL of (\d+)", x.get("notes") or "")] if m}
tot = 0.0; n_new = 0
for x in rows:
    n = x.get("notes") or ""
    if n.startswith(("PARTIAL of", "CORRECTION")): continue
    m = re.search(r"\|\s*(\d+)%TP@(\d+)", n)
    if not m: continue
    tid = str(x.get("trade_id") or "")
    if tid in done: print(f"  #{x['id']} zaten var, atlandi"); continue
    if not tid.isdigit(): print(f"  #{x['id']} trade_id sayisal degil ({tid!r}), atlandi"); continue
    if "SHORT" not in n: print(f"  #{x['id']} LONG — elle incele, atlandi"); continue
    pct, X = m.group(1), float(m.group(2))
    e, s = float(x["entry"]), float(x["size"]); ex = float(x.get("exit_price") or 0)
    miss = round((e - X) * s * LEV, 2)
    fix = round((ex - X) * s * LEV, 2) if (n.rstrip().endswith("TP") and ex > X) else 0.0
    base = {"date": x.get("date"), "dir": "SHORT", "entry": e, "stop": x.get("stop"), "tp": x.get("tp"),
            "size": s, "status": "CLOSED", "exit_date": x.get("exit_date"), "regime": x.get("regime"),
            "signal": x.get("signal"), "partial_closed": True}
    out = [dict(base, trade_id=str(int(tid) + 1), exit_price=X, pnl=miss,
                notes=f"PARTIAL of {tid} |{pct}%TP@{X:.0f} | BACKFILL 5Ara (brut)")]
    if fix:
        out.append(dict(base, trade_id=str(int(tid) + 2), exit_price=X, pnl=fix,
                        notes=f"CORRECTION ters-TP of {tid} | kalan yari @{X:.0f} (kayit {ex:.0f}) | BACKFILL 5Ara"))
    for r in out:
        print(f"  #{x['id']:>3} {'YAZ' if APPLY else 'dry'}  trade_id={r['trade_id']}  pnl=${r['pnl']:+.0f}  {r['notes'][:45]}")
        if APPLY: post(r)
        tot += r["pnl"]; n_new += 1
print(f"\n{'YAZILDI' if APPLY else 'DRY-RUN'}: {n_new} satir, toplam ${tot:+.0f}" + ("" if APPLY else "  →  yazmak icin --apply"))
