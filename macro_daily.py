#!/usr/bin/env python3
"""
macro_daily.py — makro veri günlük toplayıcı (observe-only)

Veri: yfinance (SPY, ^GSPC, DX-Y.NYB, ^TNX, BTC-USD) + Treasury direkt CSV (10Y+2Y+3M)
      + FRED DBAA (flaky retry) + Supabase snapshots (BTC NY 16:00 ET en yakın tick)
Hesap: log-ret, 7/14/30 Pearson corr (BTC vs SPY), FCI 4 kanal × %25 z-skor 2016+
Yazar: Supabase macro_daily UPSERT. Tatil (SPY NaN) = yazma.

Trader TAMAMEN BAĞIMSIZ. gdive_server.py / gdive_trader.py'ye dokunmaz.

CLI:
  --dry-run          Hesapla, YAZMA
  --backfill         2016 → bugün
  (default)          Son 60 gün (corr için min 30 gün lazım)
"""
import os, sys, io, json, time as _time, urllib.request, urllib.error, argparse
from datetime import datetime, timedelta, date as dtdate, time as dttime
from zoneinfo import ZoneInfo
import pandas as pd
import numpy as np
import yfinance as yf

SUPABASE_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY", "")
if "gigkmjutnucssgwcnegn" not in SUPABASE_URL:
    print(f"[FATAL] SUPABASE_URL yanlis proje: {SUPABASE_URL}"); sys.exit(2)
if not SUPABASE_KEY:
    print("[FATAL] SUPABASE_KEY YOK"); sys.exit(2)

START_DATE = dtdate(2016, 1, 1)
NY_TZ = ZoneInfo("America/New_York")
UTC = ZoneInfo("UTC")
TREASURY_URL = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
                "daily-treasury-rates.csv/{y}/all?type=daily_treasury_yield_curve")
FRED_DBAA_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DBAA"
UPSERT_HEADERS = {"apikey": SUPABASE_KEY, "Authorization": "Bearer " + SUPABASE_KEY,
                  "Content-Type": "application/json", "Prefer": "resolution=merge-duplicates"}

def fetch_yfinance(start, end):
    tickers = ["SPY", "^GSPC", "DX-Y.NYB", "^TNX", "BTC-USD"]
    df = yf.download(tickers, start=str(start), end=str(end + timedelta(days=1)),
                     auto_adjust=False, progress=False, group_by="column")
    close = df["Close"] if "Close" in df.columns.get_level_values(0) else df.xs("Close", level=0, axis=1)
    close.index = pd.to_datetime(close.index).date
    close = close.rename(columns={"SPY": "spy_close", "^GSPC": "gspc_close",
                                   "DX-Y.NYB": "dxy_close", "^TNX": "tnx_close",
                                   "BTC-USD": "btc_yf_close"})
    print(f"[yfinance] {len(close)} satir {close.index.min()} -> {close.index.max()}")
    return close

def fetch_treasury_year(year):
    url = TREASURY_URL.format(y=year)
    req = urllib.request.Request(url)
    with urllib.request.urlopen(req, timeout=20) as r:
        csv = r.read().decode()
    df = pd.read_csv(io.StringIO(csv))
    rename = {"Date": "date", "3 Mo": "y3m_treasury", "2 Yr": "y2_treasury", "10 Yr": "y10_treasury"}
    df = df.rename(columns=rename)
    keep = [c for c in ["date", "y3m_treasury", "y2_treasury", "y10_treasury"] if c in df.columns]
    df = df[keep].copy()
    df["date"] = pd.to_datetime(df["date"]).dt.date
    for c in ["y3m_treasury", "y2_treasury", "y10_treasury"]:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    return df

def fetch_treasury_range(start_year, end_year):
    dfs = []
    for y in range(start_year, end_year + 1):
        try:
            d = fetch_treasury_year(y); dfs.append(d)
            print(f"[Treasury {y}] {len(d)} satir")
        except Exception as e:
            print(f"[Treasury {y}] HATA {str(e)[:80]}")
    if not dfs:
        return pd.DataFrame(columns=["y10_treasury", "y2_treasury", "y3m_treasury"]).rename_axis("date")
    out = pd.concat(dfs, ignore_index=True).sort_values("date").drop_duplicates(subset="date", keep="last").set_index("date")
    return out

def fetch_fred_dbaa(retries=3, delay=5):
    for i in range(retries):
        try:
            req = urllib.request.Request(FRED_DBAA_URL)
            with urllib.request.urlopen(req, timeout=20) as r:
                csv = r.read().decode()
            df = pd.read_csv(io.StringIO(csv))
            df.columns = ["date", "baa_fred"]
            df["date"] = pd.to_datetime(df["date"]).dt.date
            df["baa_fred"] = pd.to_numeric(df["baa_fred"], errors="coerce")
            df = df.dropna().set_index("date")
            print(f"[FRED DBAA] OK deneme {i+1}, {len(df)} satir")
            return df
        except Exception as e:
            print(f"[FRED DBAA] deneme {i+1}/{retries} HATA: {str(e)[:80]}")
            if i < retries - 1: _time.sleep(delay)
    print(f"[FRED DBAA] {retries} deneme basarisiz")
    return pd.DataFrame(columns=["baa_fred"]).rename_axis("date")

def fetch_btc_snapshots(start, end):
    rows = []
    cur = max(start, dtdate(2026, 5, 1))
    while cur <= end:
        ny_dt = datetime.combine(cur, dttime(16, 0), tzinfo=NY_TZ)
        utc_target = ny_dt.astimezone(UTC)
        t_from = (utc_target - timedelta(seconds=150)).strftime("%Y-%m-%dT%H:%M:%S")
        t_to = (utc_target + timedelta(seconds=150)).strftime("%Y-%m-%dT%H:%M:%S")
        url = f"{SUPABASE_URL}/rest/v1/snapshots?timestamp=gte.{t_from}&timestamp=lte.{t_to}&select=timestamp,spot&order=timestamp.asc&limit=20"
        req = urllib.request.Request(url, headers={"apikey": SUPABASE_KEY, "Authorization": "Bearer " + SUPABASE_KEY})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                res = json.loads(r.read())
            if res:
                utc_naive = utc_target.replace(tzinfo=None)
                def dist(x):
                    ts = datetime.fromisoformat(x["timestamp"].rstrip("Z").split(".")[0])
                    return abs((ts - utc_naive).total_seconds())
                best = min(res, key=dist)
                rows.append({"date": cur, "btc_snap": best["spot"]})
        except Exception:
            pass
        cur += timedelta(days=1)
    if not rows:
        return pd.DataFrame(columns=["btc_snap"]).rename_axis("date")
    df = pd.DataFrame(rows).set_index("date")
    print(f"[snapshots BTC] {len(df)} gun")
    return df

def compute(df):
    df = df.copy().sort_index()
    df["btc_ret"] = np.log(df["btc_close"] / df["btc_close"].shift(1))
    df["spy_ret"] = np.log(df["spy_close"] / df["spy_close"].shift(1))
    for w in [7, 14, 30]:
        df[f"corr_{w}"] = df["btc_ret"].rolling(w).corr(df["spy_ret"])
    # FCI 4 kanal, z-skor 2016+ expanding (tüm panel)
    df["fci_dxy"] = (df["dxy_close"] - df["dxy_close"].mean()) / df["dxy_close"].std()
    y10 = df["y10_treasury"].fillna(df["tnx_close"])
    df["fci_10y"] = (y10 - y10.mean()) / y10.std()
    spread = df["baa_fred"] - y10
    df["fci_credit"] = (spread - spread.mean()) / spread.std()
    spx_ratio = df["gspc_close"] / df["gspc_close"].rolling(252).mean()
    df["fci_spx_mom"] = -(spx_ratio - spx_ratio.mean()) / spx_ratio.std()
    df["fci"] = df[["fci_dxy", "fci_10y", "fci_credit", "fci_spx_mom"]].mean(axis=1)
    return df

def upsert(df, dry=False):
    cols = ["btc_close", "spy_close", "gspc_close", "dxy_close", "tnx_close",
            "y10_treasury", "y2_treasury", "y3m_treasury", "baa_fred",
            "btc_ret", "spy_ret", "corr_7", "corr_14", "corr_30",
            "fci", "fci_dxy", "fci_10y", "fci_credit", "fci_spx_mom"]
    rows = []
    for d, r in df.iterrows():
        row = {"date": d.isoformat()}
        for c in cols:
            v = r.get(c)
            if v is None or (isinstance(v, float) and np.isnan(v)):
                row[c] = None  # PGRST102: tutarli anahtar seti icin null yaz
            else:
                row[c] = float(v)
        rows.append(row)
    if dry:
        print(f"\n[DRY-RUN] {len(rows)} satir YAZILMADI, son 3 ornek:")
        for r in rows[-3:]:
            print(f"  {r}")
        return
    url = f"{SUPABASE_URL}/rest/v1/macro_daily"
    for i in range(0, len(rows), 500):
        batch = rows[i:i+500]
        data = json.dumps(batch).encode()
        req = urllib.request.Request(url, data=data, headers=UPSERT_HEADERS, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                print(f"[UPSERT] {i}..{i+len(batch)} HTTP:{r.status}")
        except urllib.error.HTTPError as e:
            body = e.read()[:300] if e.fp else b""
            print(f"[UPSERT] batch {i} HATA {e.code}: {body}")

def sanity(df):
    print("\n[SANITY]")
    for w in [7, 14, 30]:
        c = df[f"corr_{w}"].dropna()
        if not c.empty:
            ok = -1.01 <= c.min() and c.max() <= 1.01
            print(f"  corr_{w}: min={c.min():+.3f} max={c.max():+.3f} {'OK' if ok else 'HATA'}")
    for label, drange in [("2020-03 COVID", (dtdate(2020, 3, 1), dtdate(2020, 4, 15))),
                          ("2022-10 pik", (dtdate(2022, 10, 1), dtdate(2022, 10, 31)))]:
        sub = df[(df.index >= drange[0]) & (df.index <= drange[1])]
        if not sub.empty and "fci" in sub.columns:
            print(f"  FCI {label}: max={sub['fci'].max():+.2f} (pozitif tepe beklenir)")
    nulls = df.isna().sum()
    worst = nulls[nulls > 0].sort_values(ascending=False).head(5)
    if not worst.empty:
        print(f"  NULL ilk 5: {dict(worst)}")

def run(start_date, end_date, dry=False):
    print(f"\n[RUN] {start_date} -> {end_date} dry={dry}")
    yf_df = fetch_yfinance(start_date, end_date)
    tsy_df = fetch_treasury_range(start_date.year, end_date.year)
    baa_df = fetch_fred_dbaa()
    btc_snap_df = fetch_btc_snapshots(start_date, end_date)
    df = yf_df.copy()
    df.index.name = "date"
    df = df.join(tsy_df, how="left").join(baa_df, how="left").join(btc_snap_df, how="left")
    df["btc_close"] = df["btc_snap"].fillna(df["btc_yf_close"])
    df = df.drop(columns=["btc_snap", "btc_yf_close"])
    before = len(df)
    df = df[df["spy_close"].notna()]
    print(f"[TATIL] {before - len(df)} tatil atildi, {len(df)} seans")
    df = compute(df)
    print("\n[SON 5 GUN]")
    show = ["btc_close", "spy_close", "y10_treasury", "baa_fred", "corr_14", "fci"]
    print(df[show].tail(5).to_string())
    sanity(df)
    upsert(df, dry=dry)

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--days", type=int, default=60)
    args = ap.parse_args()
    end = dtdate.today()
    start = START_DATE if args.backfill else end - timedelta(days=max(args.days, 30))
    run(start, end, dry=args.dry_run)
