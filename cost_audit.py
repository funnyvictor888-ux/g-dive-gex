#!/usr/bin/env python3
"""
cost_audit.py — kaldirac-maliyet bug'inin gecmise etkisi (SALT OKUNUR, Supabase'e yazmaz)

Her kapali satir icin:
  gross        = fiyat farki x size x LEV
  eski_maliyet = gross - pnl   (kayitli pnl'den geri cikarilir)
  yeni_pnl     = pnl - (LEV-1) x eski_maliyet   (maliyet dogrusal -> LEV kati)
Saglik: eski_maliyet / ((entry+exit) x size) >= 0.0007 olmali (fee 5bp + slip 2bp, her bacak).
        Disindakiler ANOMALI olarak listelenir (baska formul, backfill, veri hatasi) ve toplamdan AYRI tutulur.

Calistirma: cd /root/g-dive-gex && eval "$(grep -hE '^[[:space:]]*export[[:space:]]+SUPABASE' *.sh)" && python3 cost_audit.py
"""
import json, os, re, sys, urllib.request
from collections import defaultdict

LEV = 2.0

def env(*must):
    for k, v in os.environ.items():
        if k.startswith("SUPABASE") and all(m in k for m in must) and v:
            return v
URL = env("URL"); KEY = env("SERVICE") or env("SECRET") or env("KEY")
if not URL or not KEY:
    sys.exit("SUPABASE env yok")
req = urllib.request.Request(f"{URL.rstrip('/')}/rest/v1/trades?select=*&status=eq.CLOSED&limit=2000",
                             headers={"apikey": KEY, "Authorization": f"Bearer {KEY}"})
rows = json.loads(urllib.request.urlopen(req, timeout=30).read())

def num(x):
    try: return float(x)
    except (TypeError, ValueError): return None

def kind(notes):
    n = notes or ""
    if "PARTIAL" in n.upper(): return "PARTIAL"
    m = re.search(r"\|\s*([A-Z_]+)", n)
    return m.group(1) if m else "?"

ok, anom, skip = [], [], []
for r in rows:
    e, x, s, p = (num(r.get(k)) for k in ("entry", "exit_price", "size", "pnl"))
    if None in (e, x, s, p) or s <= 0:
        skip.append(r); continue
    sgn = 1 if str(r.get("dir")).upper().startswith("L") else -1
    gross = (x - e) * sgn * s * LEV
    cost = gross - p
    ratio = cost / ((e + x) * s)
    rec = dict(id=r.get("id"), tid=r.get("trade_id"), date=str(r.get("date"))[:10], k=kind(r.get("notes")),
               notes=(r.get("notes") or "")[-60:], gross=gross, pnl=p, cost=cost, ratio=ratio,
               new=p - (LEV - 1) * cost)
    (ok if 0.0007 - 1e-6 <= ratio <= 0.01 else anom).append(rec)

print(f"Kapali satir: {len(rows)} | saglikli: {len(ok)} | anomali: {len(anom)} | eksik veri: {len(skip)}")

by = defaultdict(lambda: [0, 0.0, 0.0, 0.0])
for t in ok:
    b = by[t["k"]]; b[0] += 1; b[1] += t["pnl"]; b[2] += t["new"]; b[3] += t["cost"]
print(f"\n{'Tip':12} {'n':>3} {'PnL eski':>10} {'PnL yeni':>10} {'fark':>8} {'eski maliyet':>13}")
for k, (n, a, b, c) in sorted(by.items(), key=lambda z: -z[1][0]):
    print(f"{k:12} {n:>3} {a:>+10.0f} {b:>+10.0f} {b - a:>+8.0f} {c:>13.0f}")
A = sum(t["pnl"] for t in ok); B = sum(t["new"] for t in ok); C = sum(t["cost"] for t in ok)
print(f"{'TOPLAM':12} {len(ok):>3} {A:>+10.0f} {B:>+10.0f} {B - A:>+8.0f} {C:>13.0f}")
print(f"\nMaliyet/notional orani: min {min(t['ratio'] for t in ok)*1e4:.1f}bp  "
      f"max {max(t['ratio'] for t in ok)*1e4:.1f}bp  (taban 7bp/bacak = fee+slip, ustu funding)" if ok else "")

if anom:
    print("\nANOMALI (toplama DAHIL DEGIL — tek tek bak):")
    for t in sorted(anom, key=lambda z: z["ratio"]):
        print(f"  id={t['id']} #{t['tid']} {t['date']} {t['k']:10} pnl={t['pnl']:+.0f} gross={t['gross']:+.0f} "
              f"maliyet={t['cost']:+.1f} oran={t['ratio']*1e4:+.1f}bp  ..{t['notes']}")
if skip:
    print(f"\nEKSIK VERI ({len(skip)}): id=" + ",".join(str(r.get('id')) for r in skip))
