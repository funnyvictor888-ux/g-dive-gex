import sys, math
from datetime import datetime, timezone
sys.path.insert(0, "/home/claude")
import options_nbp as m

# parse
e, K, c = m.parse_instrument("BTC-27DEC26-50000-C")
assert e == datetime(2026, 12, 27, 8, tzinfo=timezone.utc) and K == 50000 and c
assert m.parse_instrument("BTC-3JAN27-45000-P")[2] is False
assert m.parse_instrument("BTC-PERPETUAL") is None

# delta sanity: ATM call ~0.5+, put = call-1
dc = m.bs_delta(47000, 47000, 14/365, 0.45, True)
dp = m.bs_delta(47000, 47000, 14/365, 0.45, False)
assert 0.5 < dc < 0.53 and abs(dc - 1 - dp) < 1e-12, (dc, dp)
assert m.mny_bucket(0.5) == "ATM" and m.mny_bucket(0.2) == "OTM" and m.mny_bucket(0.01) is None
assert m.mat_bucket(0.5) == "D0" and m.mat_bucket(7) == "S" and m.mat_bucket(10) == "M" and m.mat_bucket(30) == "L"

# aggregate: OTM put taker buy (bearish) + OTM call taker sell → D negatif olmalı
ts = int(datetime(2026, 12, 13, 10, 30, tzinfo=timezone.utc).timestamp() * 1000)
tr = [
  {"trade_id": "1", "instrument_name": "BTC-27DEC26-42000-P", "index_price": 47000, "timestamp": ts, "direction": "buy",  "amount": 10},
  {"trade_id": "2", "instrument_name": "BTC-27DEC26-52000-C", "index_price": 47000, "timestamp": ts, "direction": "sell", "amount": 5},
  {"trade_id": "3", "instrument_name": "BTC-27DEC26-47000-C", "index_price": 47000, "timestamp": ts, "direction": "buy",  "amount": 2, "block_trade_id": "B1"},
  {"trade_id": "4", "instrument_name": "BTC-27DEC26-200000-C","index_price": 47000, "timestamp": ts, "direction": "buy",  "amount": 1},  # |Δ|<0.02 → atılır
]
rows, sk = m.aggregate(tr, 0.45, datetime(2026, 12, 13, 10, tzinfo=timezone.utc))
for r in rows: print(r)
print("skipped", sk)
dotm = [r for r in rows if r["mny"] == "DOTM"][0]
otm = [r for r in rows if r["mny"] == "OTM"][0]
assert dotm["a_put"] > 0 and dotm["d_dir"] < 0       # put alımı → bearish
assert otm["a_call"] < 0 and otm["d_dir"] < 0        # call satımı → bearish
assert sk == 1
assert len({tuple(sorted(r)) for r in rows}) == 1   # PGRST102: tüm satırlar aynı key seti
print("ALL OK")
