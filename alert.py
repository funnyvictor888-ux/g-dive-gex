#!/usr/bin/env python3
"""
alert.py — G-DIVE Telegram alert layer (observe-only)

Sev1 KRITIK: infra down, DD >=20%, API ban
Sev2 UYARI : DD >=15%, flow fix degradasyon, pipeline anomali
Sev3 BILGI : cosmetic, rapor, degisiklik notu

CLI   : python3 alert.py <sev 1-3> "<title>" ["<body>"]
Python: from alert import send_alert
"""
import os, sys, json, urllib.request
from datetime import datetime

TG_TOKEN = os.environ.get('TELEGRAM_BOT_TOKEN', '')
TG_CHAT_ID = os.environ.get('TELEGRAM_CHAT_ID', '')
SEV = {1: ('🚨', 'KRITIK'), 2: ('⚠️', 'UYARI'), 3: ('ℹ️', 'BILGI')}

def send_alert(severity, title, body=""):
    if not TG_TOKEN or not TG_CHAT_ID:
        print(f"[ALERT no-send sev{severity}] {title}")
        return False
    emoji, name = SEV.get(severity, ('•', '?'))
    ts = datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')
    msg = f"{emoji} *G-DIVE Sev{severity} {name}*\n*{title}*"
    if body:
        msg += f"\n\n{body}"
    msg += f"\n\n_{ts}_"
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    data = json.dumps({
        "chat_id": TG_CHAT_ID, "text": msg,
        "parse_mode": "Markdown", "disable_web_page_preview": True
    }).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            print(f"[ALERT sev{severity} HTTP:{r.status}] {title}")
            return r.status == 200
    except Exception as e:
        print(f"[ALERT FAIL sev{severity}] {e}")
        return False

if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python3 alert.py <severity 1-3> \"<title>\" [body]")
        sys.exit(1)
    sev = int(sys.argv[1])
    title = sys.argv[2]
    body = sys.argv[3] if len(sys.argv) > 3 else ""
    ok = send_alert(sev, title, body)
    sys.exit(0 if ok else 2)
