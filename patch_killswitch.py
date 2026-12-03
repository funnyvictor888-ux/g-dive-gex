#!/usr/bin/env python3
"""patch_killswitch.py — 1 Ara 2026 (EK-T / T1)

Neyi düzeltir:
 1. HALT (manual veya invariant) artık run_trader'dan erken `return` YAPMAZ.
    Açık pozisyonun TRAIL/STOP/TP/TIME/REGIME exit yönetimi (satır ~799-959) çalışmaya devam eder,
    sadece YENİ GİRİŞ engellenir (`if open_trades:` bloğundan hemen önce).
 2. DD hesabı limit=50 yerine TÜM kapalı trade'lerle yapılır (dd_trades parametresi).
 3. %15 DD'de SEV2 uyarısı (sadece print, engellemez).
 4. log_halt günde 1 kez yazar (option_notes spam fix).

Kullanım:  cd /root/g-dive-gex && python3 patch_killswitch.py
Geri alma: cp gdive_trader.py.bak-20261202-killswitch gdive_trader.py
"""
import shutil, sys, py_compile

F = "gdive_trader.py"
BAK = F + ".bak-20261202-killswitch"
src = open(F, encoding="utf-8").read()

def rep(old, new, label):
    global src
    n = src.count(old)
    if n != 1:
        sys.exit(f"[PATCH] ABORT — '{label}' anchor {n} kez bulundu (1 olmalı). Dosyaya dokunulmadı.")
    src = src.replace(old, new)
    print(f"[PATCH] OK  {label}")

# --- 1) check_invariants: dd_trades param + SEV2 uyarı -------------------------
rep('def check_invariants(open_trades, closed_trades, price):',
    'def check_invariants(open_trades, closed_trades, price, dd_trades=None):',
    "signature dd_trades")

rep('    for t in sorted(closed_trades, key=lambda x: x.get("exit_date") or ""):\n'
    '        eq+=(t.get("pnl") or 0)\n'
    '        if eq>pk: pk=eq\n',
    '    _rst = _dd_reset_ts()  # EK-T/T1: DD_RESET notu varsa peak o ana taşınır\n'
    '    _norm = lambda s: (s or "").replace("T"," ")[:16]\n'
    '    _applied = False\n'
    '    for t in sorted(dd_trades or closed_trades, key=lambda x: x.get("exit_date") or ""):\n'
    '        if _rst and not _applied and _norm(t.get("exit_date")) > _rst:\n'
    '            pk = eq; _applied = True\n'
    '        eq+=(t.get("pnl") or 0)\n'
    '        if eq>pk: pk=eq\n'
    '    if _rst and not _applied: pk = eq\n'
    '    if _rst: print(f"[TRADER] DD baz DD_RESET {_rst} sonrası")\n',
    "DD full history + reset")

# --- 1b) _dd_reset_ts helper (check_halt_status'tan hemen önce) -----------------
rep('def check_halt_status():\n',
    'def _dd_reset_ts():\n'
    '    """Son DD_RESET notunun zamanı (YYYY-MM-DD HH:MM) ya da None."""\n'
    '    import urllib.request, json as _j\n'
    '    try:\n'
    '        req=urllib.request.Request(f"{SUPABASE_URL}/rest/v1/option_notes?text=ilike.DD_RESET*&order=id.desc&limit=1",headers={"apikey":SUPABASE_KEY,"Authorization":f"Bearer {SUPABASE_KEY}"})\n'
    '        with urllib.request.urlopen(req, timeout=10) as r: rows=_j.loads(r.read())\n'
    '        return (rows[0].get("date") or "").replace("T"," ")[:16] if rows else None\n'
    '    except Exception: return None\n'
    '\n'
    'def check_halt_status():\n',
    "_dd_reset_ts helper")

rep('    if dd>=INVARIANTS["max_drawdown_pct"]: violations.append(f"MAX_DD: {dd*100:.1f}%")',
    '    if dd>=INVARIANTS["max_drawdown_pct"]: violations.append(f"MAX_DD: {dd*100:.1f}%")\n'
    '    elif dd>=0.15: print(f"[TRADER] SEV2 DD UYARI: {dd*100:.1f}% (peak ${pk:.0f}, eq ${eq:.0f}) — kill %{INVARIANTS[\'max_drawdown_pct\']*100:.0f}")\n'
    '    else: print(f"[TRADER] DD {dd*100:.1f}% (peak ${pk:.0f}, eq ${eq:.0f})")',
    "SEV2 warning")

# --- 2) log_halt günde 1 kez ----------------------------------------------------
rep('def log_halt(reason, violations):\n',
    'def log_halt(reason, violations):\n'
    '    import os as _os\n'
    '    from datetime import datetime as _dt0\n'
    '    _stamp = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), f".halt_logged_{_dt0.utcnow():%Y%m%d}")\n'
    '    if _os.path.exists(_stamp): return\n'
    '    try: open(_stamp, "w").close()\n'
    '    except Exception: pass\n',
    "log_halt daily dedupe")

# --- 3) MANUAL HALT: return yok, flag ------------------------------------------
rep('    if check_halt_status():\n',
    '    _block_new = None\n'
    '    if check_halt_status():\n',
    "block flag init")

rep('        print("[TRADER] MANUAL HALT aktif"); return',
    '        print("[TRADER] MANUAL HALT aktif — açık pozisyon yönetimi SÜRÜYOR, yeni giriş YOK"); _block_new = "manual_halt"',
    "manual halt no-return")

# --- 4) INVARIANT: tüm geçmiş ile DD, return yok --------------------------------
rep('    ok, violations = check_invariants(open_trades, closed_trades, price)',
    '    try:\n'
    '        _dd_trades = supa_get("trades?status=eq.CLOSED&select=pnl,exit_date&limit=5000") or None\n'
    '    except Exception as _e:\n'
    '        print(f"[TRADER] DD full-history fetch FAIL ({_e}) — son50 ile devam"); _dd_trades = None\n'
    '    ok, violations = check_invariants(open_trades, closed_trades, price, dd_trades=_dd_trades)',
    "invariants full DD call")

rep('        print(f"[TRADER] INVARIANT: {violations}"); log_halt("AUTO", violations); return',
    '        print(f"[TRADER] INVARIANT: {violations} — açık pozisyon yönetimi SÜRÜYOR, yeni giriş YOK"); log_halt("AUTO", violations); _block_new = _block_new or "invariant"',
    "invariant no-return")

rep('    print("[TRADER] Invariants OK")',
    '    if not _block_new: print("[TRADER] Invariants OK")',
    "invariants OK guard")

# --- 5) Yeni giriş kapısı: 'if open_trades:' (Açık trade var) bloğundan hemen önce ---
lines = src.split("\n")
anchor = [i for i, l in enumerate(lines) if 'Açık trade var — yeni açılmıyor' in l]
if len(anchor) != 1:
    sys.exit(f"[PATCH] ABORT — 'Açık trade var' anchor {len(anchor)} kez (1 olmalı). Dosyaya dokunulmadı.")
j = anchor[0]
while j >= 0 and lines[j] != "    if open_trades:":
    j -= 1
if j < 0 or anchor[0] - j > 3:
    sys.exit("[PATCH] ABORT — 'if open_trades:' satırı anchor'ın hemen üstünde değil. Dosyaya dokunulmadı.")
lines[j:j] = [
    "    # EK-T/T1 (1 Ara 2026): halt sadece YENİ GİRİŞİ keser, exit yönetimi yukarıda çalıştı",
    "    if _block_new:",
    '        print(f"[TRADER] Yeni giriş ENGELLİ ({_block_new})"); return',
]
src = "\n".join(lines)
print(f"[PATCH] OK  new-entry gate (satır {j+1})")

# --- yaz + syntax ---------------------------------------------------------------
shutil.copy2(F, BAK)
open(F, "w", encoding="utf-8").write(src)
try:
    py_compile.compile(F, doraise=True)
except py_compile.PyCompileError as e:
    shutil.copy2(BAK, F)
    sys.exit(f"[PATCH] SYNTAX HATA — geri alındı.\n{e}")
print(f"[PATCH] TAMAM. Backup: {BAK}  |  SYNTAX OK")
