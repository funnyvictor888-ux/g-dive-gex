#!/usr/bin/env python3
"""
patch_stop_fill.py — sabit STOP dolumunu cron anindaki fiyata cek (TRAIL ile ayni kural).

Neden: slip_audit 16 Ara — STOP n=4 asim tam $0 (motor stop fiyatindan dolduruyor),
TRAIL n=22 ort %7.9 asim (tick fiyatindan). Iki kural tutarsiz; STOP iyimser.
Degisiklik: LONG/SHORT STOP blogunda exit ve PnL `stop` yerine `price` ile hesaplanir.
`if price <= stop` / `if price >= stop` kosulu sagladigi icin price her zaman stop'tan kotu/esit.
Ghost/shadow bloklari (SHADOW_STOP) DOKUNULMAZ.

Kullanim (Hetzner):  cd /root/g-dive-gex && python3 patch_stop_fill.py          # kuru calisma: diff goster
                     cd /root/g-dive-gex && python3 patch_stop_fill.py --apply  # yedek al + uygula
"""
import difflib, py_compile, shutil, sys, time

F = "gdive_trader.py"
src = open(F).read()

EDITS = [
    # (eski, yeni, beklenen adet)
    ('_calc_realistic_pnl(entry, stop, size, "LONG",',  '_calc_realistic_pnl(entry, price, size, "LONG",',  1),
    ('_calc_realistic_pnl(entry, stop, size, "SHORT",', '_calc_realistic_pnl(entry, price, size, "SHORT",', 1),
    ('"status":"CLOSED","exit_price":stop,',             '"status":"CLOSED","exit_price":price,',             2),
    ('" |STOP")',                                        'f" |STOP lvl={stop:.0f} fill=tick")',               2),
    ('print(f"[TRADER] STOP LONG @${stop:.0f}',          'print(f"[TRADER] STOP LONG @${price:.0f} lvl={stop:.0f}',  1),
    ('print(f"[TRADER] STOP SHORT @${stop:.0f}',         'print(f"[TRADER] STOP SHORT @${price:.0f} lvl={stop:.0f}', 1),
]

new = src
ok = True
for old, rep, n in EDITS:
    c = new.count(old)
    if c != n:
        print(f"HATA: beklenen {n}, bulunan {c}: {old!r}")
        ok = False
    new = new.replace(old, rep)
if not ok:
    sys.exit("Hicbir sey yazilmadi. Ilgili satirlari goster: sed -n '890,905p;978,992p' gdive_trader.py")

sys.stdout.writelines(difflib.unified_diff(src.splitlines(True), new.splitlines(True), F, F + " (yeni)", n=1))

if "--apply" not in sys.argv:
    print("\nKURU CALISMA — uygulamak icin: python3 patch_stop_fill.py --apply")
    sys.exit(0)

bak = f"{F}.bak_stopfill_{time.strftime('%Y%m%d_%H%M%S')}"
shutil.copy2(F, bak)
open(F, "w").write(new)
try:
    py_compile.compile(F, doraise=True)
except py_compile.PyCompileError as e:
    shutil.copy2(bak, F)
    sys.exit(f"Derleme hatasi, yedekten geri alindi: {e}")
print(f"\nUYGULANDI. Yedek: {bak}")
print(f"Geri alma: cp {bak} {F}")
