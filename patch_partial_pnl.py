#!/usr/bin/env python3
"""patch_partial_pnl.py — 5 Ara 2026: FRAC TP muhasebe hatası düzeltmesi (SHORT bloğu)

Hata 1: FRAC TP size'ı yarıya indiriyor ama kapanan yarının PnL'ini HİÇBİR YERE yazmıyordu.
        → Artık kapanan yarı ayrı CLOSED trade satırı olarak yazılır (trade_id = parent+1, notes "PARTIAL of <id>").
          Kill switch DD, dashboard, growth_check otomatik doğru toplar.
Hata 2: Yeni TP = put_sup*0.97 fiyatın ÜSTÜNE düşebiliyordu (SHORT) → sonraki tick sahte "TP", kalan yarı yanlış fiyattan kaydı.
        → next_wall >= price ise orijinal TP korunur.

LONG bloğu canlıda kapalı (shadow-only); ayrı patch'le ele alınacak.
Kullanım:  cd /root/g-dive-gex && python3 patch_partial_pnl.py
Geri alma: cp gdive_trader.py.bak-20261205-partial gdive_trader.py
"""
import shutil, sys, py_compile

F = "gdive_trader.py"; BAK = F + ".bak-20261205-partial"
src = open(F, encoding="utf-8").read()

OLD = '''                    new_size = size / 2
                    next_wall = put_sup * 0.97 if put_sup else tp * 0.97
                    supa_patch(f"trades?trade_id=eq.{trade_id}", {'''
NEW = '''                    new_size = size / 2
                    next_wall = put_sup * 0.97 if put_sup else tp * 0.97
                    if next_wall >= price: next_wall = tp  # 5 Ara: SHORT TP fiyatin ALTINDA kalmali (yoksa aninda sahte TP)
                    try:  # 5 Ara: kapanan yarinin PnL'i ayri CLOSED satir (onceden kayboluyordu)
                        _pp, _ = _calc_realistic_pnl(entry, price, new_size, "SHORT", t.get("date",""), cfg["leverage"])
                        supa_post("trades", {"trade_id": str(int(trade_id) + 1), "date": t.get("date",""), "dir": "SHORT",
                            "entry": entry, "stop": stop, "tp": tp, "size": new_size, "status": "CLOSED",
                            "exit_price": price, "exit_date": datetime.utcnow().isoformat(), "pnl": round(_pp, 2),
                            "regime": t.get("regime"), "signal": t.get("signal"), "partial_closed": True,
                            "notes": f"PARTIAL of {trade_id} |{int(cfg['third_tp']*100)}%TP@{price:.0f}"})
                        print(f"[TRADER] PARTIAL kaydi #{trade_id}: yari @{price:.0f} pnl=${_pp:.0f}")
                    except Exception as _e:
                        print(f"[TRADER] PARTIAL kayit HATA (trade devam eder): {_e}")
                    supa_patch(f"trades?trade_id=eq.{trade_id}", {'''

n = src.count(OLD)
if n != 1:
    sys.exit(f"[PATCH] ABORT — SHORT FRAC TP anchor {n} kez (1 olmali). Dosyaya dokunulmadi.")
shutil.copy2(F, BAK)
open(F, "w", encoding="utf-8").write(src.replace(OLD, NEW))
try:
    py_compile.compile(F, doraise=True)
except py_compile.PyCompileError as e:
    shutil.copy2(BAK, F); sys.exit(f"[PATCH] SYNTAX HATA — geri alindi\n{e}")
print(f"[PATCH] OK  SHORT FRAC TP: partial kaydi + TP yon kontrolu | backup {BAK} | SYNTAX OK")
