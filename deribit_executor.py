#!/usr/bin/env python3
"""
deribit_executor.py — Deribit API client (altyapı Adim 3a+3b+3c+3d)

MODE (env DERIBIT_MODE):
  dry     — hic API cagirisi, print mock (default, en guvenli)
  testnet — test.deribit.com (sahte para, 100 BTC bonus)
  live    — www.deribit.com (GERCEK PARA, en son aktive)

Fonksiyonlar:
  Read-only: ping, get_account_summary, get_positions, get_open_orders
  Write    : place_limit_order, place_market_order, place_stop_market,
             modify_order, cancel_order, cancel_all
  Smoke    : smoke_test (limit $20k, cok altta, cancel — safe)

Trader TAMAMEN BAGIMSIZ. gdive_server/gdive_trader'a dokunmaz.

CLI:
  python3 deribit_executor.py <ping|account|positions|orders|smoke_test>
"""
import os, sys, json, time, urllib.request, urllib.error, urllib.parse

MODE = os.environ.get('DERIBIT_MODE', 'dry').lower()
CLIENT_ID = os.environ.get('DERIBIT_CLIENT_ID', '')
CLIENT_SECRET = os.environ.get('DERIBIT_CLIENT_SECRET', '')
API_URL = os.environ.get('DERIBIT_API_URL', 'https://test.deribit.com/api/v2')

if MODE not in ('dry', 'testnet', 'live'):
    print(f"[FATAL] DERIBIT_MODE gecersiz: {MODE} (dry/testnet/live)"); sys.exit(2)
if MODE == 'live' and 'test.deribit.com' in API_URL:
    print(f"[FATAL] MODE=live ama API_URL testnet: {API_URL}"); sys.exit(2)
if MODE == 'testnet' and 'test.deribit.com' not in API_URL:
    print(f"[FATAL] MODE=testnet ama API_URL testnet degil: {API_URL}"); sys.exit(2)

# ---------- Auth (3a) ----------
_token_cache = {'access_token': None, 'expires_at': 0}

def _auth():
    if MODE == 'dry':
        return 'DRY_TOKEN'
    now = time.time()
    if _token_cache['access_token'] and _token_cache['expires_at'] - 60 > now:
        return _token_cache['access_token']
    url = f"{API_URL}/public/auth?grant_type=client_credentials&client_id={CLIENT_ID}&client_secret={CLIENT_SECRET}"
    r = urllib.request.urlopen(url, timeout=10).read()
    res = json.loads(r).get('result', {})
    _token_cache['access_token'] = res['access_token']
    _token_cache['expires_at'] = now + res.get('expires_in', 900)
    return _token_cache['access_token']

def _call(endpoint, params=None, private=False):
    if MODE == 'dry':
        print(f"[DRY {endpoint}] params={params}")
        return {'dry_run': True, 'endpoint': endpoint, 'params': params}
    qs = '?' + urllib.parse.urlencode(params) if params else ''
    url = f"{API_URL}/{endpoint}{qs}"
    headers = {'Authorization': f"Bearer {_auth()}"} if private else {}
    req = urllib.request.Request(url, headers=headers)
    try:
        r = urllib.request.urlopen(req, timeout=15).read()
        return json.loads(r).get('result')
    except urllib.error.HTTPError as e:
        body = e.read().decode()[:300]
        print(f"[CALL {endpoint} HTTPError {e.code}] {body}")
        return None

# ---------- Read-only (3b) ----------
def ping():
    return _call('public/get_time')

def get_account_summary(currency='BTC'):
    return _call('private/get_account_summary', {'currency': currency}, private=True)

def get_positions(currency='BTC'):
    return _call('private/get_positions', {'currency': currency}, private=True)

def get_open_orders(currency='BTC'):
    return _call('private/get_open_orders_by_currency', {'currency': currency}, private=True)

# ---------- Write (3c) ----------
def place_limit_order(instrument, side, amount, price, label=None, post_only=True, reduce_only=False):
    endpoint = 'private/buy' if side.lower() == 'buy' else 'private/sell'
    params = {'instrument_name': instrument, 'amount': amount, 'type': 'limit',
              'price': price, 'post_only': str(post_only).lower(),
              'reduce_only': str(reduce_only).lower()}
    if label: params['label'] = label
    return _call(endpoint, params, private=True)

def place_market_order(instrument, side, amount, label=None, reduce_only=False):
    endpoint = 'private/buy' if side.lower() == 'buy' else 'private/sell'
    params = {'instrument_name': instrument, 'amount': amount, 'type': 'market',
              'reduce_only': str(reduce_only).lower()}
    if label: params['label'] = label
    return _call(endpoint, params, private=True)

def place_stop_market(instrument, side, amount, trigger_price, trigger='mark_price', label=None, reduce_only=False):
    endpoint = 'private/buy' if side.lower() == 'buy' else 'private/sell'
    params = {'instrument_name': instrument, 'amount': amount, 'type': 'stop_market',
              'trigger_price': trigger_price, 'trigger': trigger,
              'reduce_only': str(reduce_only).lower()}
    if label: params['label'] = label
    return _call(endpoint, params, private=True)

def modify_order(order_id, new_price=None, new_amount=None):
    params = {'order_id': order_id}
    if new_price is not None: params['price'] = new_price
    if new_amount is not None: params['amount'] = new_amount
    return _call('private/edit', params, private=True)

def cancel_order(order_id):
    return _call('private/cancel', {'order_id': order_id}, private=True)

def cancel_all(currency='BTC', kind=None):
    params = {'currency': currency}
    if kind: params['kind'] = kind
    return _call('private/cancel_all_by_currency', params, private=True)

# ---------- Smoke test ----------
def smoke_test():
    """Guvenli test: BTC-PERP limit buy 10 contracts @ $20,000 (spotun yarisi, fill imkansiz) + cancel."""
    if MODE == 'live':
        print("[SMOKE] MODE=live icin DEVRE DISI"); return
    print(f"[SMOKE] MODE={MODE}")
    print("[1/3] Limit buy 10 contracts @ $20,000 (post_only, spotun cok altinda)")
    r = place_limit_order('BTC-PERPETUAL', 'buy', 10, 20000, label='smoke-test', post_only=True)
    if not r or (isinstance(r, dict) and r.get('dry_run')):
        print("  (dry/null)"); return
    order = r.get('order', {})
    oid = order.get('order_id')
    print(f"  Order ID: {oid}  state: {order.get('order_state')}  price: {order.get('price')}")
    if not oid: print("  order_id YOK, cancel atlandi"); return
    print("[2/3] Open orders check")
    for o in (get_open_orders('BTC') or []):
        if o.get('label') == 'smoke-test':
            print(f"  FOUND: {o.get('order_id')[:12]} {o.get('direction')} {o.get('amount')} @ {o.get('price')}")
    print(f"[3/3] Cancel {oid}")
    print(f"  Result: {cancel_order(oid)}")

# ---------- CLI ----------
def _fmt_account(acc):
    if not acc or (isinstance(acc, dict) and acc.get('dry_run')): print("  (dry mock)"); return
    for k in ['equity', 'balance', 'available_funds', 'initial_margin', 'maintenance_margin', 'total_pl']:
        print(f"  {k:22s} {acc.get(k)}")

def _fmt_positions(pos):
    if not pos: print("  (pozisyon yok)"); return
    if isinstance(pos, dict) and pos.get('dry_run'): print("  (dry mock)"); return
    for p in pos:
        print(f"  {p.get('instrument_name')} dir={p.get('direction')} size={p.get('size')} avg={p.get('average_price')} pl={p.get('floating_profit_loss')}")

def _fmt_orders(orders):
    if not orders: print("  (acik order yok)"); return
    if isinstance(orders, dict) and orders.get('dry_run'): print("  (dry mock)"); return
    for o in orders:
        print(f"  {o.get('order_id')[:12]} {o.get('instrument_name')} {o.get('direction')} {o.get('order_type')} amt={o.get('amount')} price={o.get('price')} state={o.get('order_state')}")

def main():
    print(f"[deribit_executor] MODE={MODE} URL={API_URL}")
    if len(sys.argv) < 2:
        print("Usage: python3 deribit_executor.py <ping|account|positions|orders|smoke_test>"); sys.exit(1)
    cmd = sys.argv[1]
    if cmd == 'ping': print(f"ping: {ping()}")
    elif cmd == 'account': print("[ACCOUNT BTC]"); _fmt_account(get_account_summary('BTC'))
    elif cmd == 'positions': print("[POSITIONS BTC]"); _fmt_positions(get_positions('BTC'))
    elif cmd == 'orders': print("[OPEN ORDERS BTC]"); _fmt_orders(get_open_orders('BTC'))
    elif cmd == 'smoke_test': smoke_test()
    else: print(f"Bilinmeyen: {cmd}"); sys.exit(1)

if __name__ == '__main__':
    main()
