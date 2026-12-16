#!/bin/bash
# run_bridge.sh — exec_bridge cron wrapper (trader'dan 2 dk sonra: 2-59/5 * * * *)
# Anahtar ICERMEZ: Supabase env'i mevcut wrapper'lardan, Deribit env'i deribit_env.sh'den okur.
cd /root/g-dive-gex || exit 1
eval "$(grep -hE '^[[:space:]]*export[[:space:]]+SUPABASE' run_c4_cron.sh)"
set -a; . ./deribit_env.sh; set +a

export BRIDGE_MODE="${BRIDGE_MODE:-dry}"        # dry -> testnet'e gecis: bu satiri BILINCLI degistir
export BRIDGE_VENUE="deribit"
export BRIDGE_SCALE="1.0"
export BRIDGE_MAX_QTY="1.0"
export DERIBIT_MODE="testnet"                    # BRIDGE_MODE=dry iken kopru bunu zaten dry'a zorlar

/usr/bin/python3 exec_bridge.py >> bridge.log 2>&1
