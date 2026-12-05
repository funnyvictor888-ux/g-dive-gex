#!/usr/bin/env python3
"""growth_check.py — Peters & Gell-Mann (2016) "Evaluating gambles using dynamics" uygulaması

Soru: Sistem ZAMAN İÇİNDE tek bir hesabı büyütüyor mu? (ensemble/ortalama $ değil)
  - Aritmetik ortalama ($/trade): sadece SABİT size (toplamsal dinamik) için anlamlı
  - Zaman-ortalaması büyüme g = mean ln(1+r): size equity ile ölçeklenirse (çarpımsal) doğru ölçü
  - k* = g'yi maksimize eden size çarpanı (Kelly). k*<1 → mevcut size fazla; k*=0 → hiç oynama

Kullanım (Hetzner, /root/g-dive-gex):
  eval "$(grep -hE '^[[:space:]]*export[[:space:]]+SUPABASE' *.sh)"
  python3 growth_check.py            # trades tablosu (C4 canlı)
  python3 growth_check.py --since 2026-11-08   # LONG shadow-only sonrası
"""
import os, sys, json, math, urllib.request

CAPITAL = 10000.0
since = sys.argv[sys.argv.index("--since") + 1] if "--since" in sys.argv else None

u = os.environ.get("SUPABASE_URL")
k = os.environ.get("SUPABASE_KEY") or os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
if not (u and k):
    sys.exit("SUPABASE env yok — önce eval satırını çalıştır.")
req = urllib.request.Request(f"{u}/rest/v1/trades?status=eq.CLOSED&select=id,trade_id,pnl,exit_date,notes&limit=5000",
                             headers={"apikey": k, "Authorization": f"Bearer {k}"})
rows = sorted(json.loads(urllib.request.urlopen(req, timeout=15).read()), key=lambda x: x.get("exit_date") or "")
# 5 Ara: PARTIAL / CORRECTION satirlarini ana trade'e birlestir (trade basi istatistik bozulmasin)
import re as _re
_by = {str(x.get("trade_id")): x for x in rows}
_keep = []
for x in rows:
    m = _re.match(r"(?:PARTIAL|CORRECTION ters-TP) of (\d+)", x.get("notes") or "")
    if m and m.group(1) in _by:
        p = _by[m.group(1)]; p["pnl"] = float(p.get("pnl") or 0) + float(x.get("pnl") or 0)
    else:
        _keep.append(x)
print(f"(birlestirme: {len(rows)} satir -> {len(_keep)} trade)")
rows = _keep

# r_i = pnl / equity_before (tüm geçmiş üzerinden equity, filtre sadece raporlamada)
eq, recs = CAPITAL, []
for x in rows:
    p = float(x.get("pnl") or 0)
    recs.append({"id": x.get("id"), "d": (x.get("exit_date") or "")[:10], "pnl": p, "r": p / eq,
                 "dir": ("LONG" if " LONG " in f" {x.get('notes') or ''} " else "SHORT")})
    eq += p

def report(label, rs):
    n = len(rs)
    if n < 2:
        print(f"\n== {label}: n={n} — yetersiz"); return
    pn = [x["pnl"] for x in rs]; r = [x["r"] for x in rs]
    mu = sum(r) / n
    sd = math.sqrt(sum((v - mu) ** 2 for v in r) / (n - 1))
    if min(r) <= -1: print("  UYARI: tek trade equity'yi sıfırlıyor"); return
    g = sum(math.log1p(v) for v in r) / n
    # k*: g(k)=mean ln(1+k r) maksimumu, k∈[0, kmax), ln argümanı >0 kalacak şekilde
    kmax = min((-1 / v for v in r if v < 0), default=50) * 0.999
    grid = [i * kmax / 2000 for i in range(2001)]
    gk = lambda kk: sum(math.log1p(kk * v) for v in r) / n
    kbest = max(grid, key=gk)
    wins = sum(1 for v in pn if v > 0)
    print(f"\n== {label}  (n={n}, {rs[0]['d']} → {rs[-1]['d']})")
    print(f"  Toplam ${sum(pn):+.0f} | ort ${sum(pn)/n:+.1f}/trade | win {wins}/{n} = %{100*wins/n:.0f}")
    print(f"  μ (ortalama getiri/trade)       = {mu*100:+.3f}%   t = {mu/(sd/math.sqrt(n)):+.2f}")
    print(f"  g (zaman-ort. büyüme/trade)     = {g*100:+.3f}%   [μ−σ²/2 ≈ {(mu-sd*sd/2)*100:+.3f}%]")
    print(f"  σ/trade = {sd*100:.2f}%  →  volatilite sürtünmesi σ²/2 = {sd*sd/2*100:.3f}%/trade")
    print(f"  k* (Kelly size çarpanı, mevcut=1.0) = {kbest:.2f}   g(k*) = {gk(kbest)*100:+.3f}%/trade")
    for kk in (0.5, 1.0, 1.5, 2.0, 3.0):
        if kk < kmax: print(f"    size x{kk:<3} → g = {gk(kk)*100:+.3f}%/trade")
        else:         print(f"    size x{kk:<3} → BATIŞ (en kötü trade equity'yi siler)")
    # --- Kuyruk asimetrisi (Taleb: kazandıran kuyruk açık, kaybettiren kuyruk kapalı olmalı) ---
    W = sorted([v for v in pn if v > 0], reverse=True); L = sorted([v for v in pn if v < 0])
    if W and L:
        aw, al = sum(W)/len(W), sum(L)/len(L)
        top3 = sum(W[:3]) / sum(W) * 100
        m3 = sum((v - mu) ** 3 for v in r) / n / (sd ** 3) if sd > 0 else 0
        print(f"  KUYRUK: ort kazanç ${aw:.0f} / ort kayıp ${al:.0f} → oran {aw/abs(al):.2f}  |  "
              f"en büyük kazanç ${W[0]:.0f} / en büyük kayıp ${L[0]:.0f} → {W[0]/abs(L[0]):.2f}")
        print(f"          çarpıklık {m3:+.2f} (+ = sağ kuyruk)  |  en iyi 3 kazanç toplam kârın %{top3:.0f}'i  |  "
              f"en kötü kayıp / ort kayıp = {L[0]/al:.1f}x (sol kuyruk sıkılığı)")
    verdict = ("NEGATİF — hiçbir size'da zamanla büyümüyor" if kbest == 0 else
               f"pozitif; büyümeyi maksimize eden size mevcudun {kbest:.1f} katı" +
               (" (mevcut size Kelly üstü → küçült)" if kbest < 1 else " (mevcut size Kelly altı)"))
    print(f"  SONUÇ: {verdict}")

sel = [x for x in recs if not since or x["d"] >= since]
report("TÜMÜ" if not since else f"{since} sonrası", sel)
report("sadece SHORT", [x for x in sel if x["dir"] == "SHORT"])
print("\nNot: n<30 → k* çok gürültülü; yön için oku, büyüklük için değil. Fat-tail (tek büyük kayıp) örnekte yoksa k* abartılı çıkar.")
