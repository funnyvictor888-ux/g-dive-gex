#!/bin/bash
cd /root/g-dive-gex
source alert_env.sh
python3 watchdog.py >> watchdog.log 2>&1
