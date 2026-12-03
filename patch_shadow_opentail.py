#!/usr/bin/env python3
"""patch_shadow_opentail.py — 3 Ara 2026 (EK-T / Taleb: kazandıran kuyruğu kesme)

Mevcut trailing_shadow altyapısına "AÇIK KUYRUK" varyantı ekler. CANLI TRADER'A DOKUNMAZ.
  - SHADOW_TRAIL_PCTS'e 0.03 eklenir → canlıyla aynı %3 trail, ama TP YOK, %33 partial YOK, DTE/TIME exit YOK.
  - Shadow satırına gerçek trade'in STOP'u yazılır (shadow_stop) ve run_trailing_shadow stop'u uygular.
    (Önceki tasarımda shadow'da STOP yoktu: lehe hiç gitmeyen ghost sonsuza kadar OPEN kalıyordu → kayıplar
     shadow PnL'e hiç girmiyordu = iyimser bias. Bu patch yeni satırlarda bunu düzeltir.)

ÖNCE Supabase SQL editor'da (gigkmjutnucssgwcnegn):
    ALTER TABLE trailing_shadow ADD COLUMN IF NOT EXISTS shadow_stop numeric;

Kullanım:  cd /root/g-dive-gex && python3 patch_shadow_opentail.py
Geri alma: cp gdive_trader.py.bak-20261203-opentail gdive_trader.py
Karşılaştırma (5-10 trade sonra): trailing_shadow WHERE shadow_trail_pct=0.03 → shadow_pnl vs real_pnl (aynı trade_id)
"""
import shutil, sys, py_compile

F = "gdive_trader.py"
BAK = F + ".bak-20261203-opentail"
src = open(F, encoding="utf-8").read()

def rep(old, new, label):
    global src
    n = src.count(old)
    if n != 1:
        sys.exit(f"[PATCH] ABORT — '{label}' anchor {n} kez bulundu (1 olmalı). Dosyaya dokunulmadı.")
    src = src.replace(old, new)
    print(f"[PATCH] OK  {label}")

# 1) %3 açık-kuyruk varyantı
rep('SHADOW_TRAIL_PCTS = [0.005, 0.01, 0.015]  # 30 Eki revize: canli %3 cok uzak',
    'SHADOW_TRAIL_PCTS = [0.005, 0.01, 0.015, 0.03]  # 30 Eki revize; 3 Ara: 0.03 = AÇIK KUYRUK (TP/partial/DTE yok, canlı trail ile aynı)',
    "pcts + 0.03")

# 2) açılışta gerçek STOP'u shadow'a yaz
rep('''                "shadow_trail_pct": _pct, "shadow_peak": entry,
                "shadow_status": "OPEN", "opened_date": t.get("date","")''',
    '''                "shadow_trail_pct": _pct, "shadow_peak": entry,
                "shadow_stop": (float(t.get("stop")) if t.get("stop") else None),
                "shadow_status": "OPEN", "opened_date": t.get("date","")''',
    "open: shadow_stop")

# 3) run: STOP kontrolü (trail'den önce). Eski satırlarda shadow_stop NULL → eski davranış aynen.
rep('''            sid = g.get("id")
            if d == "LONG":''',
    '''            sid = g.get("id")
            _st = g.get("shadow_stop")
            if _st and ((d == "LONG" and price <= _st) or (d != "LONG" and price >= _st)):
                pnl,_ = _calc_realistic_pnl(entry, _st, size, "LONG" if d == "LONG" else "SHORT", g.get("opened_date",""), lev)
                supa_patch(f"trailing_shadow?id=eq.{sid}", {"shadow_status":"CLOSED",
                    "shadow_exit_price":_st,"shadow_pnl":round(pnl,2),
                    "shadow_exit_date":datetime.utcnow().isoformat(),"shadow_exit_reason":"SHADOW_STOP"})
                print(f"[SHADOW] {d} #{g.get('trade_id')} pct={g.get('shadow_trail_pct')} STOP @{_st:.0f} shadow_pnl=${pnl:.0f}")
                continue
            if d == "LONG":''',
    "run: stop check")

shutil.copy2(F, BAK)
open(F, "w", encoding="utf-8").write(src)
try:
    py_compile.compile(F, doraise=True)
except py_compile.PyCompileError as e:
    shutil.copy2(BAK, F)
    sys.exit(f"[PATCH] SYNTAX HATA — geri alındı.\n{e}")
print(f"[PATCH] TAMAM. Backup: {BAK} | SYNTAX OK\n"
      "Hatırlatma: ALTER TABLE yapılmadıysa supa_post 'shadow_stop' kolonu yüzünden hata verir "
      "(try/except içinde, canlı etkilenmez ama shadow kaydı düşmez).")
