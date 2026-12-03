#!/usr/bin/env python3
"""tail_check.py — "Kaçan sağ kuyruk" ölçümü (Taleb: kazandıran kuyruğu kesme)

Soru: C4'ün sabit TP'si (6×ATR) kazanan trade'lerin kuyruğunu kesiyor mu?
Yöntem: '|TP' ile kapanan her trade için, TP anından itibaren BTC 1h barlarında
        canlı trail mantığı (%3, TRAIL_PCT) uygulanmış olsaydı nerede çıkardı → ek PnL.
Muhafazakâr: her barda önce stop kontrolü (önceki tepe/dip ile), sonra tepe/dip güncellemesi.
             Ufuk 30 gün (TIMEOUT). Partial TP (|33%TP) varsa ek PnL sadece kalan %67'ye.

UYARI: Bu bir counterfactual/hindsight ölçüsü — KARAR DEĞİL. Sadece "shadow varyant açmaya değer mi" sorusuna cevap.
       Ters yön de var: TP'siz trail, TP'ye ulaşamadan dönen trade'lerde daha erken/daha kötü çıkabilir — o kısım
       bu scriptte yok (TP'ye hiç ulaşmayan trade'ler zaten trail/stop ile kapanıyor, değişmiyor).

Kullanım (Hetzner): eval "$(grep -hE '^[[:space:]]*export[[:space:]]+SUPABASE' *.sh)"; python3 tail_check.py
"""
import os, sys, json, urllib.request
from datetime import datetime, timezone

TRAIL, LEV, HORIZON_H = 0.03, 2, 30 * 24

u = os.environ.get("SUPABASE_URL"); k = os.environ.get("SUPABASE_KEY") or os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
if not (u and k): sys.exit("SUPABASE env yok.")
H = {"apikey": k, "Authorization": f"Bearer {k}"}
def jget(url, headers=None):
    return json.loads(urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=20).read())

rows = jget(f"{u}/rest/v1/trades?status=eq.CLOSED&select=*&limit=5000", H)
REASONS = ("TP", "DTE_EXIT", "TIME_EXIT")  # kazancı erken kesebilen çıkışlar
def _reason(t): return (t.get("notes") or "").split("|")[-1].strip()
tps = [t for t in rows if _reason(t) == "TP" or (_reason(t).split(" ")[0] in REASONS[1:] and float(t.get("pnl") or 0) > 0)]
if not tps: sys.exit("TP ile kapanan trade bulunamadı (notes '|TP' içermiyor). Kolonları kontrol et: " + ", ".join(rows[0].keys()))

def ts_ms(s):
    s = (s or "").replace("Z", "+00:00").replace(" ", "T")
    d = datetime.fromisoformat(s)
    if d.tzinfo is None: d = d.replace(tzinfo=timezone.utc)
    return int(d.timestamp() * 1000)

def bars(start_ms, hours):
    out, t = [], start_ms
    while len(out) < hours:
        b = jget(f"https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1h&startTime={t}&limit=1000")
        if not b: break
        out += b; t = b[-1][0] + 3600_000
        if len(b) < 1000: break
    return [(float(x[2]), float(x[3]), float(x[4])) for x in out[:hours]]  # high, low, close

tot_act = tot_extra = 0.0
by = {}
print(f"{'id':>4} {'yön':5} {'exit':>8} {'sim_exit':>9} {'gün':>4} {'pnl':>7} {'ek_pnl':>8}  not")
for t in sorted(tps, key=lambda x: x.get("exit_date") or ""):
    notes = t.get("notes") or ""
    short = "SHORT" in notes
    px = float(t.get("exit_price") or t.get("exitPrice") or 0); size = abs(float(t.get("size") or 0))
    if not (px and size): print(f"{t.get('id'):>4} veri eksik (exit_price/size)"); continue
    frac = 0.67 if "33%TP" in notes else 1.0
    try: bs = bars(ts_ms(t.get("exit_date")), HORIZON_H)
    except Exception as e: print(f"{t.get('id'):>4} bar çekilemedi: {e}"); continue
    ext, sim, n = px, None, 0
    for n, (hi, lo, cl) in enumerate(bs, 1):
        if short and hi >= ext * (1 + TRAIL): sim = ext * (1 + TRAIL); break
        if not short and lo <= ext * (1 - TRAIL): sim = ext * (1 - TRAIL); break
        ext = min(ext, lo) if short else max(ext, hi)
    tag = ""
    if sim is None: sim = bs[-1][2] if bs else px; tag = "30g timeout/açık"
    extra = ((px - sim) if short else (sim - px)) * size * LEV * frac
    pnl = float(t.get("pnl") or 0); tot_act += pnl; tot_extra += extra
    rk = _reason(t).split(" ")[0]; a = by.setdefault(rk, [0, 0.0, 0.0, 0]); a[0] += 1; a[1] += pnl; a[2] += extra; a[3] += extra > 0
    tag = (tag + " " + rk).strip()
    print(f"{t.get('id'):>4} {'SHORT' if short else 'LONG':5} {px:>8.0f} {sim:>9.0f} {n/24:>4.1f} {pnl:>7.0f} {extra:>+8.0f}  {tag}")

print("\nÇıkış nedenine göre:")
for rk, (n_, p_, e_, pos) in by.items():
    print(f"  {rk:10} n={n_:2}  gerçek ${p_:+6.0f}  trail-only ek ${e_:+6.0f}  ({pos}/{n_} pozitif)")
print(f"\nKazançlı çıkış sayısı {len(tps)} | gerçek PnL ${tot_act:.0f} | trail-only ek PnL ${tot_extra:+.0f} "
      f"({(tot_extra/tot_act*100 if tot_act else 0):+.0f}%)")
print("Okuma: ek PnL büyük ve çoğu trade'de pozitifse → TP sağ kuyruğu kesiyor → 'TP yok, sadece trail' SHADOW varyantı aç (5-gate).\n"
      "Ek PnL ~0 veya negatifse → TP doğru yerde, kuyruk kesilmiyor, dokunma.")
