#!/usr/bin/env python3
"""
deribit_executor.py — Deribit API istemcisi, v2 (16 Ara 2026)

v1'e gore duzeltmeler:
  1) Varsayilan enstruman LINEAR BTC_USDC-PERPETUAL (miktar BTC, PnL USD — paper modeliyle ayni).
     INVERSE BTC-PERPETUAL (miktar USD!) yazma fonksiyonlarinda REDDEDILIR.
  2) Stop / trailing emirleri reduce_only=true ZORUNLU (pozisyon kapaliyken ters pozisyon acamaz).
  3) Ag hatasi / timeout artik yakalaniyor: {"unknown": True} -> cagiran query_by_label ile dogrular, KOR TEKRAR YOK.
  4) Tek tip donus: {"ok", "data", "error", "code", "unknown"} (v1: HTTP hatasinda None, ag hatasinda exception).
  5) Pozisyon/emir sorgulari linear icin currency=USDC (v1 'BTC' -> linear pozisyonlari GORMEZDI; testnet'te teyit et).
  6) Idempotency: label zorunlu; query_by_label() (private/get_order_state_by_label).
  7) Trailing stop (type=trailing_stop, trigger_offset USD). Miktar hesabi BURADA YOK -> order_sizer.plan_order().

MODE (env DERIBIT_MODE): dry (varsayilan) | testnet | live
LIVE yazma ek olarak DERIBIT_WRITE_CONFIRM=yes ister (v1'de yoktu).
CLI: python3 deribit_executor.py <ping|account|positions|orders|instrument|smoke_test>
"""
import json, os, socket, sys, time, urllib.error, urllib.parse, urllib.request

MODE = os.environ.get('DERIBIT_MODE', 'dry').lower()
CLIENT_ID = os.environ.get('DERIBIT_CLIENT_ID', '')
CLIENT_SECRET = os.environ.get('DERIBIT_CLIENT_SECRET', '')
BASES = {'testnet': 'https://test.deribit.com/api/v2', 'live': 'https://www.deribit.com/api/v2'}
if MODE not in ('dry', 'testnet', 'live'):
    raise SystemExit(f"[FATAL] DERIBIT_MODE gecersiz: {MODE} (dry/testnet/live)")
API_URL = (os.environ.get('DERIBIT_API_URL') or BASES.get(MODE, BASES['testnet'])).rstrip('/')
if MODE == 'live' and 'test.deribit.com' in API_URL:
    raise SystemExit(f"[FATAL] MODE=live ama API_URL testnet: {API_URL}")
if MODE == 'testnet' and 'test.deribit.com' not in API_URL:
    raise SystemExit(f"[FATAL] MODE=testnet ama API_URL testnet degil: {API_URL}")

INSTRUMENT = 'BTC_USDC-PERPETUAL'
CURRENCY = 'USDC'            # linear enstrumanlar USDC altinda listelenir
INVERSE = {'BTC-PERPETUAL'}
TIMEOUT = 15
_token = {'access_token': None, 'expires_at': 0}


def _res(ok, data=None, error=None, code=None, unknown=False):
    return {'ok': ok, 'data': data, 'error': error, 'code': code, 'unknown': unknown}


def _auth():
    now = time.time()
    if _token['access_token'] and _token['expires_at'] - 60 > now:
        return _token['access_token']
    if not CLIENT_ID or not CLIENT_SECRET:
        raise RuntimeError("DERIBIT_CLIENT_ID/SECRET env yok")
    q = urllib.parse.urlencode({'grant_type': 'client_credentials', 'client_id': CLIENT_ID,
                                'client_secret': CLIENT_SECRET})
    raw = urllib.request.urlopen(f"{API_URL}/public/auth?{q}", timeout=10).read()
    res = json.loads(raw).get('result') or {}
    if 'access_token' not in res:
        raise RuntimeError(f"auth basarisiz: {raw[:200]!r}")
    _token['access_token'] = res['access_token']
    _token['expires_at'] = now + res.get('expires_in', 900)
    return _token['access_token']


def _call(endpoint, params=None, private=False, write=False):
    params = {k: v for k, v in (params or {}).items() if v is not None}
    if MODE == 'dry':
        print(f"[DRY {endpoint}] {params}")
        return _res(True, {'dry_run': True, 'endpoint': endpoint, 'params': params})
    if write and MODE == 'live' and os.environ.get('DERIBIT_WRITE_CONFIRM') != 'yes':
        return _res(False, error="LIVE write blocked: DERIBIT_WRITE_CONFIRM=yes gerekli")
    for k, v in list(params.items()):
        if isinstance(v, bool):
            params[k] = str(v).lower()
    url = f"{API_URL}/{endpoint}" + ('?' + urllib.parse.urlencode(params) if params else '')
    try:
        headers = {'Authorization': f"Bearer {_auth()}"} if private else {}
    except Exception as e:
        return _res(False, error=f"auth: {e}")
    try:
        raw = urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=TIMEOUT).read()
        j = json.loads(raw)
        if 'error' in j:
            return _res(False, error=j['error'].get('message'), code=j['error'].get('code'))
        return _res(True, j.get('result'))
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors='replace')[:400]
        try:
            err = json.loads(body).get('error', {})
            return _res(False, error=f"{err.get('message')} {err.get('data') or ''}".strip(), code=err.get('code'))
        except Exception:
            return _res(False, error=f"HTTP {e.code}: {body}", code=e.code, unknown=(write and e.code >= 500))
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as e:
        return _res(False, error=f"ag hatasi: {e}", unknown=write)


def _guard(instrument):
    if instrument in INVERSE:
        return _res(False, error=f"INVERSE {instrument} yasak (miktar USD, PnL BTC) — {INSTRUMENT} kullan")
    return None


# ---------- READ ----------
def ping():                       return _call('public/get_time')
def get_instrument(inst=INSTRUMENT): return _call('public/get_instrument', {'instrument_name': inst})
def get_ticker(inst=INSTRUMENT):  return _call('public/ticker', {'instrument_name': inst})
def get_account_summary(currency=CURRENCY): return _call('private/get_account_summary', {'currency': currency}, private=True)
def get_positions(currency=CURRENCY):       return _call('private/get_positions', {'currency': currency, 'kind': 'future'}, private=True)
def get_open_orders(currency=CURRENCY):     return _call('private/get_open_orders_by_currency', {'currency': currency}, private=True)
def query_by_label(label, currency=CURRENCY):
    return _call('private/get_order_state_by_label', {'currency': currency, 'label': label}, private=True)


def get_filters(inst=INSTRUMENT):
    """order_sizer.plan_order(filters=...) icin: min_trade_amount, contract_size, tick_size"""
    r = get_instrument(inst)
    if not r['ok'] or (r['data'] or {}).get('dry_run'):
        return r
    d = r['data']
    return _res(True, {'step': d.get('contract_size'), 'min_qty': d.get('min_trade_amount'),
                       'tick': d.get('tick_size'), 'kind': d.get('kind'),
                       'settlement_currency': d.get('settlement_currency')})


# ---------- WRITE ----------
def place_market_order(side, amount, label, instrument=INSTRUMENT, reduce_only=False):
    g = _guard(instrument)
    if g: return g
    ep = 'private/buy' if side.lower() == 'buy' else 'private/sell'
    return _call(ep, {'instrument_name': instrument, 'amount': amount, 'type': 'market',
                      'label': label, 'reduce_only': reduce_only}, private=True, write=True)


def place_limit_order(side, amount, price, label, instrument=INSTRUMENT, post_only=True, reduce_only=False):
    g = _guard(instrument)
    if g: return g
    ep = 'private/buy' if side.lower() == 'buy' else 'private/sell'
    return _call(ep, {'instrument_name': instrument, 'amount': amount, 'type': 'limit', 'price': price,
                      'post_only': post_only, 'reduce_only': reduce_only, 'label': label},
                 private=True, write=True)


def place_stop_market(side, amount, trigger_price, label, instrument=INSTRUMENT, trigger='mark_price'):
    """reduce_only ZORUNLU (parametre olarak acilmaz)."""
    g = _guard(instrument)
    if g: return g
    ep = 'private/buy' if side.lower() == 'buy' else 'private/sell'
    return _call(ep, {'instrument_name': instrument, 'amount': amount, 'type': 'stop_market',
                      'trigger_price': trigger_price, 'trigger': trigger, 'reduce_only': True,
                      'label': label}, private=True, write=True)


def place_trailing_stop(side, amount, trigger_offset_usd, label, instrument=INSTRUMENT, trigger='mark_price'):
    """Deribit trailing offset USD (mutlak). C4 TRAIL_PCT=0.03 -> offset = 0.03 x fiyat (yerlestirme aninda).
    FARK: paper yuzdesel ve trough<entry olunca aktif; Deribit mutlak ve hemen aktif. Testnet'te davranisi karsilastir."""
    g = _guard(instrument)
    if g: return g
    ep = 'private/buy' if side.lower() == 'buy' else 'private/sell'
    return _call(ep, {'instrument_name': instrument, 'amount': amount, 'type': 'trailing_stop',
                      'trigger_offset': trigger_offset_usd, 'trigger': trigger, 'reduce_only': True,
                      'label': label}, private=True, write=True)


def modify_order(order_id, new_price=None, new_amount=None, new_trigger=None):
    return _call('private/edit', {'order_id': order_id, 'price': new_price, 'amount': new_amount,
                                  'trigger_price': new_trigger}, private=True, write=True)


def cancel_order(order_id):
    return _call('private/cancel', {'order_id': order_id}, private=True, write=True)


def cancel_all(currency=CURRENCY):
    return _call('private/cancel_all_by_currency', {'currency': currency}, private=True, write=True)


# ---------- smoke (testnet only, pozisyon ACMAZ) ----------
def smoke_test():
    if MODE != 'testnet':
        print("[SMOKE] sadece MODE=testnet"); return False
    steps = [('ping', ping()), ('instrument filters', get_filters()), ('account USDC', get_account_summary())]
    t = get_ticker()
    steps.append(('ticker', t))
    px = (t['data'] or {}).get('mark_price') if t['ok'] else None
    if px:
        lab = f"smk-{int(time.time())}"
        steps.append(('inverse guard', _res(bool(place_market_order('buy', 10, 'x', 'BTC-PERPETUAL')['error']), 'reddedildi')))
        steps.append(('limit buy @%50 post_only', place_limit_order('buy', 0.001, round(px * 0.5), lab)))
        q = query_by_label(lab); steps.append(('query_by_label', q))
        oid = next((o.get('order_id') for o in (q['data'] or []) if isinstance(o, dict)), None) if q['ok'] else None
        if oid: steps.append(('cancel limit', cancel_order(oid)))
        slab = f"smks-{int(time.time())}"
        steps.append(('stop reduce_only @%150', place_stop_market('buy', 0.001, round(px * 1.5), slab)))
        q2 = query_by_label(slab); steps.append(('query stop', q2))
        sid = next((o.get('order_id') for o in (q2['data'] or []) if isinstance(o, dict)), None) if q2['ok'] else None
        if sid: steps.append(('cancel stop', cancel_order(sid)))
    allok = True
    for name, r in steps:
        allok &= bool(r.get('ok'))
        print(f"  [{'OK ' if r.get('ok') else 'ERR'}] {name}: {r.get('error') or ''} "
              f"{json.dumps(r.get('data'), default=str)[:160]}")
    print("=== SMOKE " + ("GECTI ===" if allok else "BASARISIZ ==="))
    return allok


if __name__ == '__main__':
    print(f"[deribit_executor v2] MODE={MODE} URL={API_URL} INSTRUMENT={INSTRUMENT}")
    cmds = {'ping': ping, 'account': get_account_summary, 'positions': get_positions, 'orders': get_open_orders,
            'instrument': get_filters, 'smoke_test': smoke_test}
    if len(sys.argv) < 2 or sys.argv[1] not in cmds:
        print("Kullanim: " + " | ".join(cmds)); sys.exit(1)
    r = cmds[sys.argv[1]]()
    if isinstance(r, dict):
        print(json.dumps(r, indent=2, default=str)[:4000])
