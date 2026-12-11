#!/bin/bash
cd /root/g-dive-gex
eval "$(grep -hE '^[[:space:]]*export[[:space:]]+SUPABASE' run_c4_cron.sh)"
python3 /root/g-dive-gex/macro_daily.py --backfill >> /root/g-dive-gex/macro_daily.log 2>&1
echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] macro_daily tamamlandi" >> /root/g-dive-gex/macro_daily.log
