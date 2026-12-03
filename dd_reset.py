#!/usr/bin/env python3
"""dd_reset.py — EK-T/T1 kill switch çıkış prosedürü (1 Ara 2026)

INVARIANT_HALT (MAX_DD) sonrası sistemi yeniden açar: option_notes'a DD_RESET notu yazar,
gdive_trader bir sonraki tick'te peak'i o anki equity'ye taşır.

Frenler:
  - Gerekçe zorunlu (min 20 karakter).
  - Son INVARIANT_HALT notundan 24 saat geçmeden reddeder.

Kullanım (Hetzner, /root/g-dive-gex, SUPABASE env yüklü):
  python3 dd_reset.py "Gerekçe: STOP'lar normal, kod/veri artefaktı yok, chop rejimi; ..."
"""
import os, sys, json, urllib.request
from datetime import datetime, timedelta

u = os.environ.get("SUPABASE_URL")
k = os.environ.get("SUPABASE_KEY") or os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
if not (u and k):
    sys.exit("SUPABASE env yok. Önce: eval \"$(grep -hE '^[[:space:]]*export[[:space:]]+SUPABASE' *.sh)\"")
if "gigkmjutnucssgwcnegn" not in u:
    sys.exit(f"YANLIŞ PROJE: {u} — g-dive-gex (gigkmjutnucssgwcnegn) değil. Durdu.")

reason = " ".join(sys.argv[1:]).strip()
if len(reason) < 20:
    sys.exit("Gerekçe zorunlu (min 20 karakter): ne kontrol edildi, neden yeniden açılıyor.")

H = {"apikey": k, "Authorization": f"Bearer {k}"}
def get(path):
    with urllib.request.urlopen(urllib.request.Request(f"{u}/rest/v1/{path}", headers=H), timeout=10) as r:
        return json.loads(r.read())

halt = get("option_notes?text=ilike.INVARIANT_HALT*&order=id.desc&limit=1")
now = datetime.utcnow()
if halt:
    hd = (halt[0].get("date") or "").replace("T", " ")[:16]
    try:
        ht = datetime.strptime(hd, "%Y-%m-%d %H:%M")
        if now - ht < timedelta(hours=24):
            sys.exit(f"RED: son halt {hd} UTC — 24 saat dolmadan reset yok (kalan {timedelta(hours=24)-(now-ht)}).")
    except ValueError:
        print(f"UYARI: halt tarihi parse edilemedi ({hd!r}), 24h kontrolü atlandı.")
    print(f"Son halt: {halt[0].get('text')}  @ {hd}")
else:
    print("Kayıtlı INVARIANT_HALT yok (manuel reset).")

# mevcut DD bilgisi
t = get("trades?status=eq.CLOSED&select=pnl,exit_date&limit=5000")
eq = 10000 + sum((x.get("pnl") or 0) for x in t)
print(f"Reset anı equity: ${eq:.0f} (n={len(t)} kapalı trade)")

ans = input("DD_RESET yazılsın mı? [evet/hayır]: ").strip().lower()
if ans != "evet":
    sys.exit("İptal.")

row = {"text": f"DD_RESET: eq=${eq:.0f} | {reason}", "date": now.strftime("%Y-%m-%d %H:%M"), "spot": 0, "regime": "DD_RESET"}
req = urllib.request.Request(f"{u}/rest/v1/option_notes", data=json.dumps(row).encode(),
                             headers={**H, "Content-Type": "application/json", "Prefer": "return=minimal"}, method="POST")
urllib.request.urlopen(req, timeout=10)
# günlük halt stamp'ini temizle ki yeni halt olursa log düşsün
for f in os.listdir("."):
    if f.startswith(".halt_logged_"):
        os.remove(f)
print(f"DD_RESET yazıldı ({row['date']} UTC). Sonraki cron tick'inde trader peak'i ${eq:.0f}'a taşır.")
