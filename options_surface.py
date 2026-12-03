"""
options_surface.py — BTC opsiyon yüzeyi (ATM IV, 25d skew, RR25, Expected Move)
Observe-only katman, trader'a GATE DEĞİL. gdive_server.build_data()'dan çağrılır.
30 Kas dry-run teyit: 916 option, 3 Cuma vadesi, KMQuant 9.3 = EM% uyumlu.
Hata → None döner (snapshot yazımı BOZMAZ, OI fix dersi uygulanmış).
"""
import urllib.request, json, math
from datetime import datetime, timezone

BASE = "https://www.deribit.com/api/v2/public"
TIMEOUT = 10  # ≤10 sn

def _fetch(url):
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT) as r:
            return json.loads(r.read())
    except Exception:
        return None

def _norm_cdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))

def _bs_delta(S, K, T, sigma, opt_type):
    if T <= 0 or sigma <= 0: return None
    try:
        d1 = (math.log(S/K) + 0.5*sigma*sigma*T) / (sigma * math.sqrt(T))
        return _norm_cdf(d1) if opt_type == "call" else _norm_cdf(d1) - 1.0
    except Exception:
        return None

def _surface_metrics(options, spot):
    if not options: return None, None, None
    puts = [o for o in options if o["type"] == "put"]
    calls = [o for o in options if o["type"] == "call"]
    all_opts = sorted(options, key=lambda x: abs(x["strike"] - spot))
    atm_iv = all_opts[0]["iv"] if all_opts else None
    p25 = min(puts, key=lambda x: abs(x["delta"] - (-0.25))) if puts else None
    c25 = min(calls, key=lambda x: abs(x["delta"] - 0.25)) if calls else None
    return atm_iv, p25, c25

def _interp_atm_iv(target_T, friday_data):
    data = sorted([(T, iv/100.0) for T, iv in friday_data if iv is not None])
    if not data: return None
    if target_T <= data[0][0]: return data[0][1] * 100
    if target_T >= data[-1][0]: return data[-1][1] * 100
    for i in range(len(data) - 1):
        T1, iv1 = data[i]; T2, iv2 = data[i+1]
        if T1 <= target_T <= T2:
            w1 = iv1*iv1*T1; w2 = iv2*iv2*T2
            w_t = w1 + (w2-w1) * (target_T-T1) / (T2-T1)
            return math.sqrt(w_t / target_T) * 100
    return None

def compute_surface():
    bs = _fetch(f"{BASE}/get_book_summary_by_currency?currency=BTC&kind=option")
    if not bs or "result" not in bs: return None
    rows = bs["result"]
    if not rows: return None
    spots = [r.get("underlying_price") for r in rows if r.get("underlying_price")]
    spot = spots[0] if spots else None
    if not spot: return None
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    expiries = {}
    for r in rows:
        name = r.get("instrument_name", "")
        parts = name.split("-")
        if len(parts) != 4: continue
        _, exp_str, strike_str, opt_c = parts
        try:
            strike = float(strike_str)
            opt_type = "call" if opt_c == "C" else "put"
            iv = r.get("mark_iv")
            if iv is None or iv <= 0: continue
            exp_dt = datetime.strptime(exp_str, "%d%b%y").replace(tzinfo=timezone.utc, hour=8)
            exp_ms = int(exp_dt.timestamp() * 1000)
            T = (exp_ms - now_ms) / (365.25 * 24 * 3600 * 1000)
            if T <= 0: continue
            delta = _bs_delta(spot, strike, T, iv/100.0, opt_type)
            if delta is None: continue
            expiries.setdefault(exp_str, []).append({
                "strike": strike, "type": opt_type, "iv": iv,
                "T": T, "delta": delta, "exp_ms": exp_ms
            })
        except Exception:
            continue
    if not expiries: return None
    sorted_exps = sorted(expiries.items(), key=lambda x: x[1][0]["exp_ms"])
    friday_exps = []
    for exp_str, opts in sorted_exps:
        exp_dt = datetime.fromtimestamp(opts[0]["exp_ms"]/1000, tz=timezone.utc)
        if exp_dt.weekday() == 4:
            friday_exps.append((exp_str, opts, opts[0]["T"]))
    if not friday_exps: return None
    friday_result = []
    friday_atm_all = []
    for exp_str, opts, T in friday_exps:
        atm_iv, p25, c25 = _surface_metrics(opts, spot)
        if atm_iv is not None:
            friday_atm_all.append((T, atm_iv))
        if len(friday_result) < 3 and atm_iv is not None:
            p25_atm = (p25["iv"] - atm_iv) if p25 else None
            rr25 = (c25["iv"] - p25["iv"]) if (c25 and p25) else None
            em_pct = atm_iv/100.0 * math.sqrt(T) * 100 if T > 0 else None
            friday_result.append({
                "exp": exp_str,
                "days": round(T * 365.25, 2),
                "atm_iv": round(atm_iv, 2),
                "p25_iv": round(p25["iv"], 2) if p25 else None,
                "c25_iv": round(c25["iv"], 2) if c25 else None,
                "p25_atm": round(p25_atm, 2) if p25_atm is not None else None,
                "rr25": round(rr25, 2) if rr25 is not None else None,
                "p25_k": p25["strike"] if p25 else None,
                "c25_k": c25["strike"] if c25 else None,
                "em_pct": round(em_pct, 2) if em_pct is not None else None,
                "n_opt": len(opts),
            })
    iv_7d = _interp_atm_iv(7/365.25, friday_atm_all)
    iv_30d = _interp_atm_iv(30/365.25, friday_atm_all)
    term_spread = (iv_7d - iv_30d) if (iv_7d and iv_30d) else None
    return {
        "spot": round(spot, 2),
        "n_total": len(rows),
        "n_expiries": len(expiries),
        "n_friday": len(friday_exps),
        "friday": friday_result,
        "atm_iv_7d": round(iv_7d, 2) if iv_7d else None,
        "atm_iv_30d": round(iv_30d, 2) if iv_30d else None,
        "term_spread_7_30": round(term_spread, 2) if term_spread else None,
        "computed_at": datetime.now(timezone.utc).isoformat(),
    }

if __name__ == "__main__":
    import json as _j
    s = compute_surface()
    print(_j.dumps(s, indent=2))
