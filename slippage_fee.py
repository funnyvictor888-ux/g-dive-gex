#!/usr/bin/env python3
"""
slippage_fee.py — Deribit gercekci PnL modelleme (Adim 5)

Trader paper PnL'e Deribit fee + slip ekler. Backtest: trades DB'den
butun kapali trade'leri cek, her birini yeniden hesapla.

Deribit BTC-PERPETUAL (Aralik 2026 fee schedule):
  Maker: %0.00 (0bp) — rebate yok varsayim
  Taker: %0.05 (5bp)
Slippage tahmini (BTC perp yuksek likidite):
  Market order: 1 bp
  Stop market : 2 bp (volatility aware)
  Limit maker : 0 bp

C4 trader akisi varsayimi:
  Entry           : market taker (5+1 = 6 bp)
  Exit TP/DTE/REG : market taker (5+1 = 6 bp)
  Exit STOP/TRAIL : stop market  (5+2 = 7 bp)

Trader TAMAMEN BAGIMSIZ. Sadece okur, hesaplar, rapor basar.

CLI:
  python3 slippage_fee.py            # son 20 trade satir satir + ozet
  python3 slippage_fee.py --summary  # sadece ozet
  python3 slippage_fee.py --all      # tum trade'ler satir satir
"""
import os, sys, json, urllib.request, argparse

SUPABASE_URL = os.environ.get('SUPABASE_URL', '').rstrip('/')
SUPABASE_KEY = os.environ.get('SUPABASE_KEY', '')
assert 'gigkmjutnucssgwcnegn' in SUPABASE_URL, f"yanlis proje: {SUPABASE_URL}"

TAKER_FEE_BP = 5.0
MAKER_FEE_BP = 0.0
SLIP_MARKET_BP = 1.0
SLIP_STOP_BP = 2.0

def classify_exit(notes):
    n = (notes or '').upper()
    if '33%TP' in n: return 'partial_tp'
    if '|TP' in n: return 'tp'
    if 'TRAIL' in n: return 'trail'
    if 'STOP' in n: return 'stop'
    if 'DTE' in n: return 'dte'
    if 'REGIME' in n: return 'regime'
    return 'unknown'

def realistic_pnl(trade):
    entry = trade.get('entry') or 0
    exit_p = trade.get('exit_price') or 0
    size = trade.get('size') or 0
    pnl_paper = trade.get('pnl') or 0
    exit_type = classify_exit(trade.get('notes'))

    if exit_type in ('stop', 'trail'):
        exit_bp = TAKER_FEE_BP + SLIP_STOP_BP
    else:
        exit_bp = TAKER_FEE_BP + SLIP_MARKET_BP
    entry_bp = TAKER_FEE_BP + SLIP_MARKET_BP

    notional_entry = size * entry
    notional_exit = size * exit_p
    entry_cost = notional_entry * entry_bp / 10000
    exit_cost = notional_exit * exit_bp / 10000
    total_cost = entry_cost + exit_cost
    return {
        'id': trade.get('id'), 'dir': trade.get('dir'),
        'entry': entry, 'exit': exit_p, 'size': size,
        'pnl_paper': pnl_paper, 'cost': total_cost,
        'pnl_realistic': pnl_paper - total_cost,
        'exit_type': exit_type,
    }

def fetch_trades(limit=500):
    url = f"{SUPABASE_URL}/rest/v1/trades?status=eq.CLOSED&pnl=not.is.null&order=id.asc&limit={limit}&select=id,dir,entry,exit_price,pnl,size,notes"
    req = urllib.request.Request(url, headers={'apikey': SUPABASE_KEY, 'Authorization': 'Bearer ' + SUPABASE_KEY})
    return json.loads(urllib.request.urlopen(req, timeout=15).read())

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--summary', action='store_true')
    ap.add_argument('--all', action='store_true')
    args = ap.parse_args()

    trades = fetch_trades()
    real = trades  # BACKFILL dahil — gercek PnL (5 Ara muhasebe fix: partial'lar ayri satir)
    results = [realistic_pnl(t) for t in real]

    show_n = len(results) if args.all else 20
    show = results[-show_n:]

    if not args.summary:
        print(f"{'ID':>4} {'DIR':5} {'ENTRY':>8} {'EXIT':>8} {'SIZE':>8} {'EXIT_TYPE':12} {'PAPER':>9} {'COST':>7} {'NET':>9}")
        for r in show:
            print(f"{r['id']:>4} {r['dir']:5} ${r['entry']:>7.0f} ${r['exit']:>7.0f} {r['size']:>8.4f} {r['exit_type']:12} ${r['pnl_paper']:>+8.1f} ${r['cost']:>6.2f} ${r['pnl_realistic']:>+8.1f}")

    total_paper = sum(r['pnl_paper'] for r in results)
    total_cost = sum(r['cost'] for r in results)
    total_realistic = sum(r['pnl_realistic'] for r in results)
    n = len(results)
    wins_paper = sum(1 for r in results if r['pnl_paper'] > 0)
    wins_real = sum(1 for r in results if r['pnl_realistic'] > 0)
    flipped = sum(1 for r in results if r['pnl_paper'] > 0 and r['pnl_realistic'] <= 0)

    print(f"\n=== OZET (n={n}, BACKFILL dahil) ===")
    print(f"Paper PnL total      : ${total_paper:>+10.2f}")
    print(f"Fee+slip total cost  : ${total_cost:>10.2f}")
    print(f"Realistic PnL total  : ${total_realistic:>+10.2f}")
    diff_pct = (total_realistic - total_paper) / total_paper * 100 if total_paper else 0
    print(f"Degisim              : ${total_realistic - total_paper:>+10.2f} ({diff_pct:+.1f}%)")
    print(f"Ortalama cost/trade  : ${total_cost/n if n else 0:>10.2f}")
    print(f"WR (paper -> real)   : {wins_paper}/{n} -> {wins_real}/{n}")
    print(f"TP->kayip donus      : {flipped} trade (fee sonrasi + -> -)")
    print(f"Varsayim             : Entry {int(TAKER_FEE_BP+SLIP_MARKET_BP)}bp, TP/DTE {int(TAKER_FEE_BP+SLIP_MARKET_BP)}bp, STOP/TRAIL {int(TAKER_FEE_BP+SLIP_STOP_BP)}bp")

if __name__ == '__main__':
    main()
