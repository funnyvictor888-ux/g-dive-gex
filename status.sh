#!/bin/bash
# status.sh — G-DIVE tek-bakis durum ozeti (observe-only)
# Mac alias: alias gdive='ssh root@178.105.37.173 /root/g-dive-gex/status.sh'
cd /root/g-dive-gex
eval "$(grep -hE '^[[:space:]]*export[[:space:]]+SUPABASE' *.sh)"

echo "=== G-DIVE DURUM · $(date -u '+%Y-%m-%d %H:%M UTC') ==="

echo
echo "— TRADER (son 8 kritik satir) —"
tail -30 cron.log | grep -E 'Spot:|SHORT #|LONG #|Unrealized|\[TRADER\] DD|Kapali son50:|iv_crush|IV Crush|PYRAMID|Momentum Q-Score' | tail -8

echo
echo "— MAKRO (son macro_daily) —"
python3 << 'PYEOF'
import os, urllib.request, json
k=os.environ['SUPABASE_KEY']; u=os.environ['SUPABASE_URL']
def q(p):
    req = urllib.request.Request(u+p, headers={'apikey':k, 'Authorization':'Bearer '+k})
    return json.loads(urllib.request.urlopen(req, timeout=10).read())
r = q('/rest/v1/macro_daily?order=date.desc&limit=1&select=date,btc_close,spy_close,fci,corr_14,y10_treasury,baa_fred')
if r:
    m = r[0]
    def s(v, f='{:+.2f}'): return f.format(v) if v is not None else 'n/a'
    print(f"  {m['date']}  BTC=${m['btc_close']:,.0f}  SPY=${m['spy_close']:.1f}")
    print(f"  FCI={s(m.get('fci'))}  corr14={s(m.get('corr_14'))}  10Y={s(m.get('y10_treasury'), '{:.2f}')}  Baa={s(m.get('baa_fred'), '{:.2f}')}")
PYEOF

echo
echo "— SON 3 KAPANAN TRADE —"
python3 << 'PYEOF'
import os, urllib.request, json
k=os.environ['SUPABASE_KEY']; u=os.environ['SUPABASE_URL']
def q(p):
    req = urllib.request.Request(u+p, headers={'apikey':k, 'Authorization':'Bearer '+k})
    return json.loads(urllib.request.urlopen(req, timeout=10).read())
for t in q('/rest/v1/trades?status=eq.CLOSED&order=id.desc&limit=3&select=id,dir,entry,exit_price,pnl,notes'):
    pnl = t.get('pnl') or 0
    notes = (t.get('notes') or '')
    reason = notes.split('|')[-1][:14] if '|' in notes else notes[:14]
    print(f"  #{t['id']:>4d} {t['dir']:5s} ${t['entry']:>6.0f} -> ${t.get('exit_price') or 0:>6.0f}  pnl=${pnl:+6.0f}  {reason}")
PYEOF

echo
echo "— ACIK TRADE —"
python3 << 'PYEOF'
import os, urllib.request, json
k=os.environ['SUPABASE_KEY']; u=os.environ['SUPABASE_URL']
def q(p):
    req = urllib.request.Request(u+p, headers={'apikey':k, 'Authorization':'Bearer '+k})
    return json.loads(urllib.request.urlopen(req, timeout=10).read())
r = q('/rest/v1/trades?status=eq.OPEN&select=id,dir,entry,stop,tp,notes')
if not r:
    print('  (acik trade yok)')
for t in r:
    notes = (t.get('notes') or '')[:80]
    print(f"  #{t['id']} {t['dir']} Entry=${t['entry']:>6.0f} Stop=${t['stop']:>6.0f} TP=${t['tp']:>6.0f}")
    print(f"    {notes}")
PYEOF

echo
echo "— FLOW FIX SAGLIK —"
err=$(grep -c 'taker_flow_gex.*float' cron.log 2>/dev/null)
last_err=$(grep -n 'taker_flow_gex.*float' cron.log 2>/dev/null | tail -1 | cut -d: -f1)
total=$(wc -l < cron.log)
echo "  ERR sayisi: $err  (son ERR satir: ${last_err:-yok} / toplam $total)"
