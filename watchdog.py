#!/usr/bin/env python3
"""
watchdog.py — G-DIVE cron + DD + flow saglik izleyici
Cron: */10 * * * * /root/g-dive-gex/run_watchdog.sh

Sev1 KRITIK:
  - cron.log 10dk+ hareketsiz
  - DD >= 20% (INVARIANTS kill switch yakin)
Sev2 UYARI:
  - DD >= 15%
Sev3 BILGI:
  - taker_flow_gex ERR artisi (6 Ara fix regresyon)
  - DD normale dondu (bilgi)

State: /tmp altinda (reboot reset OK)
"""
import os, sys, re, subprocess, time
from pathlib import Path

sys.path.insert(0, '/root/g-dive-gex')
from alert import send_alert

CRON_LOG = Path('/root/g-dive-gex/cron.log')
STATE_DIR = Path('/tmp')
CRON_MAX_AGE_SEC = 10 * 60

def check_cron():
    if not CRON_LOG.exists():
        send_alert(1, "cron.log YOK", "Dosya bulunamadi: /root/g-dive-gex/cron.log")
        return
    age = time.time() - CRON_LOG.stat().st_mtime
    age_min = int(age / 60)
    if age > CRON_MAX_AGE_SEC:
        send_alert(1, f"Cron hareketsiz {age_min}dk",
                   "cron.log uzun suredir yazilmadi. Trader/snapshot cron durmus olabilir.")

def check_dd():
    tail = subprocess.run(['tail', '-50', str(CRON_LOG)], capture_output=True, text=True).stdout
    matches = re.findall(r'\[TRADER\] DD ([\d.]+)%', tail)
    if not matches:
        return
    dd = float(matches[-1])
    flag = STATE_DIR / 'wd_dd_state'
    current = '20' if dd >= 20 else ('15' if dd >= 15 else 'ok')
    last = flag.read_text().strip() if flag.exists() else 'ok'
    if current != last:
        if current == '20':
            send_alert(1, f"DD %{dd:.1f} KILL SWITCH YAKIN",
                       "INVARIANTS tetiklenmek uzere (max_drawdown_pct=0.20). dd_reset.py sureci gerekli.")
        elif current == '15':
            send_alert(2, f"DD %{dd:.1f} SEV2 esigi",
                       "Kill switch %20'ye yaklasiyor. Pozisyon gozden gecirme.")
        elif current == 'ok' and last != 'ok':
            send_alert(3, "DD normale dondu", f"DD %{dd:.1f} (%15 altina indi).")
        flag.write_text(current)

def check_flow_err():
    if not CRON_LOG.exists():
        return
    out = subprocess.run(['grep', '-c', 'taker_flow_gex.*float', str(CRON_LOG)],
                         capture_output=True, text=True).stdout.strip()
    try:
        total_err = int(out)
    except:
        total_err = 0
    baseline_file = STATE_DIR / 'wd_flow_err_baseline'
    baseline = int(baseline_file.read_text().strip()) if baseline_file.exists() else total_err
    diff = total_err - baseline
    if diff > 0:
        send_alert(3, f"Flow ERR +{diff} (toplam {total_err})",
                   "taker_flow_gex hatasi son 10dk icinde yeniden tetiklendi. 6 Ara fix regresyonu olabilir.")
    baseline_file.write_text(str(total_err))

if __name__ == "__main__":
    check_cron()
    check_dd()
    check_flow_err()
