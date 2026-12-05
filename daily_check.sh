#!/bin/bash
# daily_check.sh — G-DIVE C4 günlük kontrol (5 Ara: PARTIAL/CORRECTION satırları ana trade'e birleştirilir)
cd /root/g-dive-gex
eval "$(grep -hE '^[[:space:]]*export[[:space:]]+SUPABASE' *.sh)"
echo "== LOG =="; tail -40 cron.log | grep -E "\] DD [0-9]|SHORT #|LONG #|SEV2|ENGELLİ|INVARIANT|PARTIAL|Traceback" | tail -4
python3 - <<'EOF'
import os,re,json,urllib.request
u=os.environ["SUPABASE_URL"];k=os.environ["SUPABASE_KEY"];H={"apikey":k,"Authorization":f"Bearer {k}"}
g=lambda p:json.loads(urllib.request.urlopen(urllib.request.Request(f"{u}/rest/v1/{p}",headers=H),timeout=15).read())
rows=g("trades?status=eq.CLOSED&select=id,trade_id,pnl,exit_date,notes&order=id&limit=5000")
by={str(x["trade_id"]):x for x in rows}; trades=[]
for x in rows:
    m=re.match(r"(?:PARTIAL|CORRECTION ters-TP) of (\d+)",x.get("notes") or "")
    if m and m.group(1) in by: p=by[m.group(1)]; p["pnl"]=float(p["pnl"] or 0)+float(x["pnl"] or 0); p["_partial"]=True
    else: trades.append(x)
tot=sum(float(x["pnl"] or 0) for x in trades)
print(f"== OMUR BOYU (birlesik): {len(trades)} trade, ${tot:+.0f} ==")
print("== SON 5 KAPANAN (ana+partial) ==")
for x in trades[-5:][::-1]:
    print(f"  #{x['id']} {(x.get('exit_date') or '')[:16]} ${float(x['pnl'] or 0):+.0f}  {(x.get('notes') or '').split('|')[-1].strip()[:28]}{'  [+partial]' if x.get('_partial') else ''}")
print("== ACIK KUYRUK: shadow 0.03 vs canli (ana+partial) ==")
sh=g("trailing_shadow?shadow_trail_pct=eq.0.03&shadow_stop=not.is.null&select=trade_id,shadow_status,shadow_pnl")
tl=ts=0
for s in sh:
    L=by.get(str(s["trade_id"]))
    if s["shadow_status"]=="CLOSED" and L:
        lp=float(L["pnl"] or 0); sp=float(s["shadow_pnl"] or 0); tl+=lp; ts+=sp
        print(f"  {s['trade_id']}: canli ${lp:+.0f} | shadow ${sp:+.0f} | fark ${sp-lp:+.0f}")
    else: print(f"  {s['trade_id']}: shadow {s['shadow_status']} / canli {'KAPALI' if L else 'ACIK'}")
print(f"  TOPLAM: canli ${tl:+.0f} | shadow ${ts:+.0f} | fark ${ts-tl:+.0f}")
EOF
