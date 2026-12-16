#!/usr/bin/env python3
"""
patch_cost_lev.py — _calc_realistic_pnl maliyetini ekonomik pozisyon (size x leverage) uzerinden hesapla.

Bug: gross = fark x size x leverage, ama fee/slippage/funding = fiyat x size (leverage YOK)
     -> tum maliyetler 2x kaldiracta yari yariya eksik.
Kanit: #54 eski formulle tam -207.49 cikiyor (gross -201.58, maliyet 5.91, 1.261 gun).
       Duzeltilmis: maliyet 11.82 -> -213.40.

Kontroller (hepsi gecmeden YAZMAZ):
  1) Degisecek 2 satir tam 1'er kez bulunmali
  2) Tum _calc_realistic_pnl cagrilari leverage argumani gecirmeli (yoksa default=1 sessizce eski davranis)
  3) Regresyon: eski/yeni fonksiyon ayni girdiyle -> gross ayni, maliyet tam 2x (lev=2), #54 = -207.49 / -213.40
  4) --apply: yedek + py_compile, hata olursa geri al

Kullanim: cd /root/g-dive-gex && python3 patch_cost_lev.py            # kuru
          cd /root/g-dive-gex && python3 patch_cost_lev.py --apply
"""
import ast, difflib, py_compile, re, shutil, sys, time
from datetime import datetime, timedelta

F = "gdive_trader.py"
src = open(F).read()

EDITS = [
    ("    notional_in = entry * size\n",
     "    notional_in = entry * size * leverage   # 16 Ara: maliyet ekonomik pozisyon uzerinden (gross ile tutarli)\n"),
    ("    notional_out = exit_price * size\n",
     "    notional_out = exit_price * size * leverage\n"),
]
fail = False
new = src
for old, rep in EDITS:
    c = new.count(old)
    if c != 1:
        print(f"HATA 1: beklenen 1, bulunan {c}: {old!r}"); fail = True
    new = new.replace(old, rep)

# --- 2) cagri yerleri: her cagri 6 argumanli olmali ---
tree = ast.parse(src)
calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
         and getattr(n.func, "id", None) == "_calc_realistic_pnl"]
print(f"\n_calc_realistic_pnl cagri sayisi: {len(calls)}")
for n in sorted(calls, key=lambda z: z.lineno):
    nargs = len(n.args) + len(n.keywords)
    lev = ast.unparse(n.args[5]) if len(n.args) >= 6 else next(
        (ast.unparse(k.value) for k in n.keywords if k.arg == "leverage"), None)
    flag = "OK " if lev else "YOK"
    print(f"  [{flag}] satir {n.lineno}: leverage={lev}")
    if not lev:
        fail = True
        print("        HATA 2: leverage gecirilmiyor -> default=1, duzeltme bu cagrida etkisiz kalir")

# --- 3) regresyon ---
def load(code):
    t = ast.parse(code)
    fn = next(n for n in t.body if isinstance(n, ast.FunctionDef) and n.name == "_calc_realistic_pnl")
    cfg = next(n for n in t.body if isinstance(n, ast.Assign)
               and getattr(n.targets[0], "id", None) == "COST_CONFIG")
    ns = {}
    exec(compile(ast.Module(body=[cfg, fn], type_ignores=[]), F, "exec"), ns)
    return ns["_calc_realistic_pnl"]

old_f, new_f = load(src), load(new)
opened = (datetime.utcnow() - timedelta(days=1.261)).strftime("%Y-%m-%d %H:%M")
args = (47174.67, 48596.24, 0.0709, "SHORT", opened, 2)
po, bo = old_f(*args); pn, bn = new_f(*args)
go, gn = bo["gross"], bn["gross"]
co, cn = go - po, gn - pn
print(f"\nRegresyon #54 (1.261 gun): gross eski={go} yeni={gn} | maliyet eski={co:.2f} yeni={cn:.2f} "
      f"| pnl eski={po:.2f} yeni={pn:.2f}")
if abs(go - gn) > 1e-9:
    print("HATA 3: gross degisti"); fail = True
if abs(cn - 2 * co) > 0.02:
    print("HATA 3: maliyet tam 2x degil"); fail = True
if abs(po - (-207.49)) > 0.15:
    print(f"UYARI: eski pnl -207.49 bekleniyordu ({po:.2f}) — dakika yuvarlamasi olabilir, buyukse DUR")
p1, _ = old_f(47174.67, 48596.24, 0.0709, "SHORT", opened, 1)
p1n, _ = new_f(47174.67, 48596.24, 0.0709, "SHORT", opened, 1)
if abs(p1 - p1n) > 1e-9:
    print("HATA 3: lev=1'de sonuc degismemeliydi"); fail = True

if fail:
    sys.exit("\nKontrol basarisiz — HICBIR SEY YAZILMADI.")

print()
sys.stdout.writelines(difflib.unified_diff(src.splitlines(True), new.splitlines(True), F, F + " (yeni)", n=1))
if "--apply" not in sys.argv:
    print("\nTUM KONTROLLER GECTI. KURU CALISMA — uygulamak icin: python3 patch_cost_lev.py --apply"); sys.exit(0)

bak = f"{F}.bak_costlev_{time.strftime('%Y%m%d_%H%M%S')}"
shutil.copy2(F, bak)
open(F, "w").write(new)
try:
    py_compile.compile(F, doraise=True)
except py_compile.PyCompileError as e:
    shutil.copy2(bak, F); sys.exit(f"Derleme hatasi, geri alindi: {e}")
print(f"\nUYGULANDI. Yedek: {bak}\nGeri alma: cp {bak} {F}")
