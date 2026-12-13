#!/usr/bin/env python3
"""
options_nbp.py — Deribit BTC opsiyon Net Buying Pressure (NBP) toplayıcı.
OBSERVE-ONLY. Trader'a (gdive_server.py / gdive_trader.py) DOKUNMAZ.

Kaynak: Alexander, Deng, Feng, Wan (2023), "Net buying pressure and the
information in bitcoin option trades", Journal of Financial Markets.
(arXiv 2109.02776)

Paper tanımı (birebir):
  A_{j,k,t} = Σ (taker BUY delta-ağırlıklı hacim) − Σ (taker SELL delta-ağırlıklı hacim)
              j ∈ {call, put}, k = moneyness bucket, t = saat
  Moneyness = |BS delta|, sigma = 15 günlük realized vol (IV DEĞİL — endojenlik)
     DOTM 0.02–0.125 | OTM 0.125–0.375 | ATM 0.375–0.625 | ITM 0.625–0.875 | DITM 0.875–0.98
  Vade: S 1–7g | M 8–21g | L 22g+   (<1g paper'da yok → 'D0' ayrı tutulur)
  Yönsel talep    D = (A_C − A_P) / 2
  Volatilite talep V = (A_C + A_P) / 2

Kullanım:
  python3 options_nbp.py                 # son tam saat
  python3 options_nbp.py --hours 24      # son 24 tam saat (backfill derinliği API'ye bağlı)
  python3 options_nbp.py --dry-run       # Supabase'e yazmaz, tabloyu basar
Env: SUPABASE_URL, SUPABASE_KEY (service_role — preflight.sh ile doğrula)
"""
import argparse
import math
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import requests

DERIBIT = "https://www.deribit.com/api/v2/public"
TABLE = "options_nbp"
MONTHS = {m: i for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}

MNY_BUCKETS = [("DOTM", 0.02, 0.125), ("OTM", 0.125, 0.375), ("ATM", 0.375, 0.625),
               ("ITM", 0.625, 0.875), ("DITM", 0.875, 0.98)]


# ---------------------------------------------------------------- helpers
def norm_cdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bs_delta(S, K, T, sigma, is_call):
    """r=0 (paper ile uyumlu basitleştirme; BTC opsiyonları inverse, fark ihmal)."""
    if T <= 0 or sigma <= 0 or S <= 0 or K <= 0:
        return None
    d1 = (math.log(S / K) + 0.5 * sigma * sigma * T) / (sigma * math.sqrt(T))
    return norm_cdf(d1) if is_call else norm_cdf(d1) - 1.0


def parse_instrument(name):
    """BTC-27DEC26-50000-C → (expiry_utc, strike, is_call). Deribit vade 08:00 UTC."""
    try:
        _, exp, strike, cp = name.split("-")
        day = int(exp[:-5]); mon = MONTHS[exp[-5:-2]]; yr = 2000 + int(exp[-2:])
        expiry = datetime(yr, mon, day, 8, 0, tzinfo=timezone.utc)
        return expiry, float(strike), cp == "C"
    except Exception:
        return None


def mny_bucket(abs_delta):
    for name, lo, hi in MNY_BUCKETS:
        if lo < abs_delta <= hi:
            return name
    return None  # paper: 0.02–0.98 dışı atılır


def mat_bucket(days):
    if days < 1:
        return "D0"
    if days <= 7:
        return "S"
    if days <= 21:
        return "M"
    return "L"


def get(method, params, retries=3):
    for i in range(retries):
        try:
            r = requests.get(f"{DERIBIT}/{method}", params=params, timeout=20)
            r.raise_for_status()
            return r.json()["result"]
        except Exception as e:
            if i == retries - 1:
                raise
            time.sleep(2 * (i + 1))


# ---------------------------------------------------------------- data
def realized_vol_15d(now_ms):
    """15 günlük yıllık RV, BTC-PERPETUAL günlük kapanışlardan (log-ret, 365 gün)."""
    start = now_ms - 20 * 86400 * 1000
    res = get("get_tradingview_chart_data", {
        "instrument_name": "BTC-PERPETUAL", "start_timestamp": start,
        "end_timestamp": now_ms, "resolution": "1D"})
    closes = [c for c in res["close"] if c]
    closes = closes[-16:]
    if len(closes) < 10:
        raise RuntimeError(f"RV için yetersiz bar: {len(closes)}")
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
    mu = sum(rets) / len(rets)
    var = sum((x - mu) ** 2 for x in rets) / (len(rets) - 1)
    return math.sqrt(var * 365)


def fetch_trades(start_ms, end_ms):
    """Pencere içindeki tüm BTC opsiyon trade'leri, sayfalı, trade_id ile dedup."""
    seen, out = set(), []
    cursor = start_ms
    while True:
        res = get("get_last_trades_by_currency_and_time", {
            "currency": "BTC", "kind": "option", "start_timestamp": cursor,
            "end_timestamp": end_ms, "count": 1000, "sorting": "asc"})
        trades = res.get("trades", [])
        new = [t for t in trades if t["trade_id"] not in seen]
        for t in new:
            seen.add(t["trade_id"])
        out.extend(new)
        if not res.get("has_more") or not trades:
            break
        last_ts = trades[-1]["timestamp"]
        # Aynı ms'de >1000 trade olursa sonsuz döngü kalkanı
        cursor = last_ts if new else last_ts + 1
        time.sleep(0.2)
    return out


# ---------------------------------------------------------------- core
def aggregate(trades, sigma, hour_start):
    """Tek saatlik trade listesi → long-format satırlar (mny × mat)."""
    acc = defaultdict(lambda: {"a_call": 0.0, "a_put": 0.0, "n": 0, "n_block": 0})
    skipped = 0
    for t in trades:
        p = parse_instrument(t["instrument_name"])
        if p is None:
            skipped += 1
            continue
        expiry, K, is_call = p
        S = t["index_price"]
        ts = datetime.fromtimestamp(t["timestamp"] / 1000, tz=timezone.utc)
        days = (expiry - ts).total_seconds() / 86400
        d = bs_delta(S, K, days / 365.0, sigma, is_call)
        if d is None:
            skipped += 1
            continue
        mb = mny_bucket(abs(d))
        if mb is None:
            skipped += 1
            continue
        sign = 1.0 if t["direction"] == "buy" else -1.0   # direction = taker yönü
        usd = sign * t["amount"] * abs(d) * S             # delta-ağırlıklı, USD
        key = (mb, mat_bucket(days))
        acc[key]["a_call" if is_call else "a_put"] += usd
        acc[key]["n"] += 1
        if t.get("block_trade_id"):
            acc[key]["n_block"] += 1

    rows = []
    for (mb, matb), v in sorted(acc.items()):
        rows.append({
            "hour_utc": hour_start.isoformat(),
            "mny": mb, "mat": matb,
            "a_call": round(v["a_call"], 2), "a_put": round(v["a_put"], 2),
            "d_dir": round((v["a_call"] - v["a_put"]) / 2, 2),
            "v_vol": round((v["a_call"] + v["a_put"]) / 2, 2),
            "n_trades": v["n"], "n_block": v["n_block"],
            "rv15": round(sigma, 4),
        })
    return rows, skipped


def upsert(rows):
    url = os.environ["SUPABASE_URL"].rstrip("/") + f"/rest/v1/{TABLE}"
    key = os.environ["SUPABASE_KEY"]
    r = requests.post(url, json=rows, timeout=30, params={"on_conflict": "hour_utc,mny,mat"},
                      headers={"apikey": key, "Authorization": f"Bearer {key}",
                               "Content-Type": "application/json",
                               "Prefer": "resolution=merge-duplicates,return=minimal"})
    if r.status_code >= 300:
        raise RuntimeError(f"Supabase {r.status_code}: {r.text[:300]}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=int, default=1)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    now = datetime.now(timezone.utc)
    last_full = now.replace(minute=0, second=0, microsecond=0)   # bu saatin başı = son tam saatin sonu
    sigma = realized_vol_15d(int(now.timestamp() * 1000))
    print(f"[nbp] RV15={sigma:.3f}  saatler={a.hours}")

    total = 0
    for h in range(a.hours, 0, -1):
        hs = last_full - timedelta(hours=h)
        he = hs + timedelta(hours=1)
        trades = fetch_trades(int(hs.timestamp() * 1000), int(he.timestamp() * 1000) - 1)
        rows, skipped = aggregate(trades, sigma, hs)
        print(f"[nbp] {hs:%Y-%m-%d %H}:00  trades={len(trades)} skip={skipped} rows={len(rows)}")
        if a.dry_run:
            for r in rows:
                print("   ", r["mny"], r["mat"], f"D={r['d_dir']:>14,.0f}",
                      f"V={r['v_vol']:>14,.0f}", f"n={r['n_trades']}")
        elif rows:
            upsert(rows)
        total += len(rows)
    print(f"[nbp] OK rows={total}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"[nbp] HATA: {e}", file=sys.stderr)
        sys.exit(1)
