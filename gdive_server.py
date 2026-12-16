#!/usr/bin/env python3
"""
G-DIVE Deribit Data Server — localhost:7432
Deribit public API'den BTC options verisi çeker, GEX/IV hesaplar.
Kullanım: python3 gdive_server.py
"""

import json, math, time, threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.request import urlopen, Request
from urllib.error import URLError
from urllib.parse import urlparse, parse_qs
from flip_zone_gate import evaluate_flip_zone, fetch_atr_4h, to_dict as flip_zone_to_dict
from pyramid import compute_pyramid as _compute_pyramid

import os
PORT = int(os.environ.get("PORT", 7432))
CACHE_TTL = 60  # saniye
BTC_PERP = "BTC-PERPETUAL"

def claude_complete(prompt, max_tokens=500):
    """Groq API'ye istek gönderir, JSON string döndürür."""
    groq_key = os.environ.get("GROQ_API_KEY", "")
    if not groq_key:
        return None
    try:
        body = json.dumps({
            "model": "llama-3.1-8b-instant",
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": prompt}]
        }).encode()
        req = Request(
            "https://api.groq.com/openai/v1/chat/completions",
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {groq_key}"
            },
            method="POST"
        )
        with urlopen(req, timeout=30) as r:
            resp = json.loads(r.read())
            raw = resp["choices"][0]["message"]["content"]
            return raw
    except Exception as e:
        print(f"[ERR] groq_complete: {e}")
        return None

# ── FOMC / FED ─────────────────────────────────────────────────────
FOMC_RSS = "https://www.federalreserve.gov/feeds/press_monetary.xml"
_fomc_cache = {"text": None, "title": "—", "date": "—", "fetched_at": 0}
FOMC_TTL = 3600 * 6  # 6 saat

def fetch_fomc_statement():
    """Fed RSS'ten son FOMC açıklamasını çeker. 6 saatte bir yeniler."""
    now = time.time()
    if _fomc_cache["text"] and (now - _fomc_cache["fetched_at"]) < FOMC_TTL:
        return _fomc_cache
    try:
        req = Request(FOMC_RSS, headers={"User-Agent": "gdive/1.0"})
        with urlopen(req, timeout=12) as r:
            raw = r.read().decode("utf-8", errors="ignore")

        # XML'i basit string parse ile işle (lxml yok)
        import re
        items = re.findall(r"<item>(.*?)</item>", raw, re.DOTALL)
        title, date, link = "FOMC Statement", "", ""
        for item in items:
            t = re.search(r"<title><!\[CDATA\[(.*?)\]\]>|<title>(.*?)</title>", item)
            d = re.search(r"<pubDate>(.*?)</pubDate>", item)
            l = re.search(r"<link>(.*?)</link>|<guid>(.*?)</guid>", item)
            if t:
                title_txt = (t.group(1) or t.group(2) or "").strip()
                kws = ["federal open market", "fomc", "federal funds", "monetary policy"]
                if any(k in title_txt.lower() for k in kws):
                    title = title_txt
                    date = (d.group(1) or "").strip() if d else ""
                    link = (l.group(1) or l.group(2) or "").strip() if l else ""
                    break

        # Sayfadan metin çek
        text = ""
        if link and link.startswith("http"):
            try:
                req2 = Request(link, headers={"User-Agent": "gdive/1.0"})
                with urlopen(req2, timeout=12) as r2:
                    html = r2.read().decode("utf-8", errors="ignore")
                # Script/style temizle, düz metin al
                html = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", html, flags=re.DOTALL)
                html = re.sub(r"<[^>]+>", " ", html)
                html = re.sub(r"\s+", " ", html).strip()
                text = html[:3000]
            except Exception as e:
                print(f"[FOMC] page fetch error: {e}")

        if not text:
            # RSS description'dan al
            desc_m = re.search(r"<description><!\[CDATA\[(.*?)\]\]>|<description>(.*?)</description>", raw, re.DOTALL)
            text = (desc_m.group(1) or desc_m.group(2) or "")[:2000] if desc_m else "FOMC verisi alınamadı."

        _fomc_cache.update({"text": text, "title": title, "date": date[:30], "fetched_at": now})
        print(f"[FOMC] Fetched: {title[:60]}")
        return _fomc_cache

    except Exception as e:
        print(f"[FOMC] fetch error: {e}")
        if not _fomc_cache["text"]:
            _fomc_cache["text"] = "FOMC verisi alınamadı. Son bilinen: Fed faiz oranını sabit tuttu."
            _fomc_cache["title"] = "FOMC (hata)"
            _fomc_cache["date"] = "—"
        return _fomc_cache

# ── LLM FILTER ─────────────────────────────────────────────────────
_llm_filter_cache = {"result": None, "gamma_score": None, "regime": None, "fetched_at": 0}
LLM_FILTER_TTL = 300  # 5 dakika

def run_llm_filter(gamma_score, regime):
    """
    Gamma sinyalini FOMC + Deribit verileriyle LLM'e filtreden geçirir.
    ONAYLA / VETO / NÖTR döndürür.
    Sonucu 5 dakika cache'ler, aynı gamma/regime gelirse cache'den döner.
    """
    now = time.time()
    cached = _llm_filter_cache
    if (cached["result"] and
        cached["gamma_score"] == round(gamma_score, 2) and
        cached["regime"] == regime and
        (now - cached["fetched_at"]) < LLM_FILTER_TTL):
        return cached["result"]

    # Gamma sinyali
    threshold = 0.25
    if gamma_score >= threshold:
        action = "LONG"
    elif gamma_score <= -threshold:
        action = "SHORT"
    else:
        return {
            "verdict": "NÖTR", "confidence": 1.0, "action": "BEKLE",
            "reasoning": "Gamma skoru eşik altında, trade sinyali yok.",
            "veto_reasons": None,
            "fomc_title": "—", "fomc_date": "—"
        }

    # Veri topla
    fomc = fetch_fomc_statement()

    # Deribit verisi cache'den al — ham OI/strike verisi (arxiv 2512.17923)
    deribit_summary = "Deribit verisi bekleniyor."
    onchain_summary = "On-chain verisi bekleniyor."
    raw_strike_data = ""
    with cache["lock"]:
        cd = cache.get("data")
        if cd:
            mq = cd.get("menthorq", {})
            spot = cd.get("spot", 0)
            deribit_summary = (
                f"P/C OI: {cd.get('pc_ratio', '?')} | "
                f"Front IV: {cd.get('front_iv', '?')}% | "
                f"IV Rank: {cd.get('iv_rank', '?')}% | "
                f"Net GEX: {cd.get('total_net_gex', '?')}M | "
                f"Term Shape: {cd.get('term_shape', '?')} | "
                f"MQ Score: {mq.get('score', '?')} ({mq.get('regime', '?')}) | "
                f"Dealer Bias: {mq.get('dealer_bias', '?')} | "
                f"Flow Score: {mq.get('flow_score', '?')} | "
                f"Funding Rate: {cd.get('funding', {}).get('rate', '?')}"
            )
            ga = cd.get("gamma_analysis", {})
            onchain_summary = (
                f"Spot: ${spot:,.0f} | "
                f"HVL: ${cd.get('hvl', '?'):,} | "
                f"Flip mesafesi: {ga.get('flip_distance_pct', '?')}% | "
                f"Flip yakın: {ga.get('flip_near', False)} | "
                f"Neg pocket: {ga.get('in_neg_pocket', False)} | "
                f"Max Pain: ${cd.get('max_pain', '?'):,} | "
                f"Call Resistance: ${cd.get('call_resistance', '?'):,} | "
                f"Put Support: ${cd.get('put_support', '?'):,} | "
                f"Expiry: {cd.get('expiry', {}).get('days_to_expiry', '?')} gün | "
                f"RV 30d: {cd.get('hv_30d', '?')}% | "
                f"IV-RV spread: {round(cd.get('front_iv', 0) - cd.get('hv_30d', 0), 1)}%"
            )
            # Ham strike/OI verisi (arxiv bulgusuna göre %30 daha iyi sinyal)
            pos_nodes = cd.get("pos_gex_nodes", [])[:5]
            neg_nodes = cd.get("neg_gex_nodes", [])[:5]
            term_ivs = cd.get("term_ivs", [])[:4]
            if pos_nodes or neg_nodes:
                raw_strike_data = "HAM GEX STRIKE TABLOSU (spot etrafı):\n"
                raw_strike_data += "Pozitif GEX (Call ağırlıklı, dealer long gamma):\n"
                for n in pos_nodes:
                    dist = round((n["strike"] - spot) / spot * 100, 1) if spot else 0
                    raw_strike_data += f"  Strike ${n['strike']:,} | GEX +{n['net_gex']}M | spot'tan {dist:+.1f}%\n"
                raw_strike_data += "Negatif GEX (Put ağırlıklı, dealer short gamma):\n"
                for n in neg_nodes:
                    dist = round((n["strike"] - spot) / spot * 100, 1) if spot else 0
                    raw_strike_data += f"  Strike ${n['strike']:,} | GEX {n['net_gex']}M | spot'tan {dist:+.1f}%\n"
            if term_ivs:
                raw_strike_data += "TERM STRUCTURE (ATM IV per expiry):\n"
                for t in term_ivs:
                    raw_strike_data += f"  {t['expiry']}: IV {t['iv']}%\n"
            # Taker flow verisi
            tf = cd.get("taker_flow", {})
            if tf:
                raw_strike_data += (
                    f"TAKER FLOW GEX (son 100 işlem):\n"
                    f"  Taker alım: ${tf.get('taker_buy_volume_usd', 0):,.0f} | "
                    f"Taker satım: ${tf.get('taker_sell_volume_usd', 0):,.0f}\n"
                    f"  Net flow: ${tf.get('net_taker_flow_usd', 0):,.0f} | "
                    f"Oran: {tf.get('flow_ratio', 0):+.2f}\n"
                    f"  Dealer yönü: {tf.get('dealer_direction', '?')} | "
                    f"Sinyal: {tf.get('flow_gex_signal', '?')} | "
                    f"Call/Put taker: {tf.get('call_put_taker_ratio', '?')}\n"
                )

    prompt = f"""Sen bir BTC options trading risk filtresinsin.
Gamma sistemi {action} sinyali üretti (skor: {gamma_score:+.3f}, rejim: {regime}).
Görevin: makro ve sentiment verilerini değerlendirip bu sinyali ONAYLA veya VETO et.

FED/FOMC [{fomc.get('date', '—')}]:
{fomc.get('text', 'Veri yok')[:1200]}

DERİBİT SENTIMENT:
{deribit_summary}

GEX & ON-CHAIN:
{onchain_summary}

{raw_strike_data}

Karar kriterleri:
- ONAYLA: Makro/sentiment {action} yönünü destekliyor veya nötr
- VETO: Makro/sentiment {action} ile açıkça çelişiyor  
- NÖTR: Karışık sinyaller, net karar yok

Sadece JSON döndür:
{{"verdict":"ONAYLA"|"VETO"|"NÖTR","confidence":<0-1>,"reasoning":<50-80 kelime Türkçe>,"veto_reasons":<sadece VETO ise string listesi, diğerleri null>}}"""

    raw = claude_complete(prompt, max_tokens=400)
    if not raw:
        result = {
            "verdict": "NÖTR", "confidence": 0.0, "action": action,
            "reasoning": "LLM API'ye ulaşılamadı. ANTHROPIC_API_KEY kontrol edin.",
            "veto_reasons": None,
            "fomc_title": fomc.get("title", "—"),
            "fomc_date": fomc.get("date", "—")
        }
    else:
        try:
            # JSON bloğunu metinden çıkar
            import re as _re
            raw_clean = raw.replace("```json", "").replace("```", "").strip()
            # İlk { ile son } arasını al
            match = _re.search(r'\{.*\}', raw_clean, _re.DOTALL)
            if match:
                raw_clean = match.group(0)
            result = json.loads(raw_clean)
            result["action"] = action
            result["fomc_title"] = fomc.get("title", "—")
            result["fomc_date"] = fomc.get("date", "—")
        except Exception as e:
            print(f"[LLM Filter] JSON parse error: {e} | raw: {raw[:200]}")
            result = {
                "verdict": "NÖTR", "confidence": 0.0, "action": action,
                "reasoning": f"LLM yanıt parse hatası: {str(e)[:60]}",
                "veto_reasons": None,
                "fomc_title": fomc.get("title", "—"),
                "fomc_date": fomc.get("date", "—")
            }

    _llm_filter_cache.update({
        "result": result,
        "gamma_score": round(gamma_score, 2),
        "regime": regime,
        "fetched_at": now
    })
    print(f"[LLM Filter] {action} → {result.get('verdict')} (conf: {result.get('confidence', 0):.2f})")
    return result

# ── Deribit API ────────────────────────────────────────────────────
def deribit_get(method, params={}):
    base = "https://deribit.com/api/v2/public/"
    qs = "&".join(f"{k}={v}" for k, v in params.items())
    url = f"{base}{method}?{qs}"
    req = Request(url, headers={"User-Agent": "gdive/1.0"})
    try:
        with urlopen(req, timeout=10) as r:
            return json.loads(r.read())["result"]
    except Exception as e:
        print(f"[ERR] {method}: {e}")
        return None

# ── Spot fiyat ─────────────────────────────────────────────────────
def fetch_spot():
    urls = [
        ("coingecko", "https://api.coingecko.com/api/v3/simple/price?ids=bitcoin&vs_currencies=usd"),
        ("binance", "https://api.binance.com/api/v3/ticker/price?symbol=BTCUSDT"),
    ]
    for name, url in urls:
        try:
            from urllib.request import urlopen, Request
            req = Request(url, headers={"User-Agent":"gdive/1.0"})
            with urlopen(req, timeout=8) as r:
                import json
                data = json.loads(r.read())
                if name == "coingecko":
                    return float(data["bitcoin"]["usd"])
                else:
                    return float(data["price"])
        except Exception as e:
            print(f"[ERR] spot/{name}: {e}")
    return None

# ── Tüm BTC opsiyonları (özet) ─────────────────────────────────────
def fetch_book_summary():
    r = deribit_get("get_book_summary_by_currency", {"currency": "BTC", "kind": "option"})
    return r if r else []

# ── Term structure için ATM IV ─────────────────────────────────────
def _exp_to_days(exp_str):
    """Deribit expiry '8JUN26' / '16JUN26' -> bugune kadar gun (locale-bagimsiz)."""
    import re
    from datetime import datetime
    MONTHS = {"JAN":1,"FEB":2,"MAR":3,"APR":4,"MAY":5,"JUN":6,
              "JUL":7,"AUG":8,"SEP":9,"OCT":10,"NOV":11,"DEC":12}
    try:
        m = re.match(r"(\d{1,2})([A-Z]{3})(\d{2})", exp_str.strip().upper())
        if not m:
            return 30.0
        day, mon, yr = int(m.group(1)), MONTHS[m.group(2)], 2000+int(m.group(3))
        exp = datetime(yr, mon, day)
        return max((exp - datetime.utcnow()).total_seconds()/86400.0, 0.01)
    except Exception:
        return 30.0


def fetch_term_structure(spot, summaries):
    from collections import defaultdict
    by_expiry = defaultdict(list)
    for s in summaries:
        name = s.get("instrument_name", "")
        parts = name.split("-")
        if len(parts) < 4:
            continue
        expiry = parts[1]
        strike = float(parts[2])
        opt_type = parts[3]
        iv = s.get("mark_iv") or s.get("bid_iv") or 0
        if iv and iv > 0:
            by_expiry[expiry].append({"strike": strike, "type": opt_type, "iv": iv})

    term = []
    for expiry, opts in sorted(by_expiry.items()):
        if not opts:
            continue
        atm = min(opts, key=lambda x: abs(x["strike"] - spot))
        atm_opts = [o for o in opts if o["strike"] == atm["strike"]]
        if atm_opts:
            iv_avg = sum(o["iv"] for o in atm_opts) / len(atm_opts)
            term.append({"expiry": expiry, "iv": round(iv_avg, 2), "days": _exp_to_days(expiry)})

    return term[:8]

# ── GEX Hesaplama ──────────────────────────────────────────────────
def black_scholes_gamma(S, K, T, r, sigma):
    if T <= 0 or sigma <= 0:
        return 0
    try:
        d1 = (math.log(S / K) + (r + 0.5 * sigma**2) * T) / (sigma * math.sqrt(T))
        return math.exp(-0.5 * d1**2) / (S * sigma * math.sqrt(2 * math.pi * T))
    except:
        return 0

def parse_expiry_days(expiry_str):
    months = {"JAN":1,"FEB":2,"MAR":3,"APR":4,"MAY":5,"JUN":6,
               "JUL":7,"AUG":8,"SEP":9,"OCT":10,"NOV":11,"DEC":12}
    try:
        day = int(expiry_str[:2])
        mon = expiry_str[2:5]
        yr = 2000 + int(expiry_str[5:])
        import datetime
        exp_date = datetime.date(yr, months[mon], day)
        today = datetime.date.today()
        return max((exp_date - today).days, 0)
    except:
        return 30

def calc_gex(spot, summaries):
    from collections import defaultdict
    gex_by_strike = defaultdict(float)

    for s in summaries:
        name = s.get("instrument_name", "")
        parts = name.split("-")
        if len(parts) < 4:
            continue
        expiry = parts[1]
        strike = float(parts[2])
        opt_type = parts[3]

        oi = s.get("open_interest", 0) or 0
        iv = (s.get("mark_iv") or 0) / 100
        days = parse_expiry_days(expiry)
        T = days / 365.0

        if oi <= 0 or iv <= 0 or T <= 0:
            continue

        gamma = black_scholes_gamma(spot, strike, T, 0.0, iv)
        gex_usd = gamma * oi * spot * spot

        if opt_type == "C":
            gex_by_strike[strike] += gex_usd
        else:
            gex_by_strike[strike] -= gex_usd

    result = []
    for strike, gex in sorted(gex_by_strike.items()):
        gex_m = round(gex / 1e6, 2)
        if abs(gex_m) > 0.1:
            result.append({"strike": strike, "net_gex": gex_m})

    return result

def total_gamma_at(price, summaries):
    """Verilen fiyat seviyesinde toplam dealer gamma ($). Dealer-sign: call +, put -.
    NOT: bu varsayim SPX icin standart; BTC/Deribit covered-call yapisinda supheli
    (memory'de kayitli ayni uyari GEX/vanna icin de gecerli). Observe-only, tutarlilik icin ayni."""
    total = 0.0
    for s in summaries:
        parts = s.get("instrument_name", "").split("-")
        if len(parts) < 4:
            continue
        try:
            strike = float(parts[2])
        except Exception:
            continue
        opt_type = parts[3]
        oi = s.get("open_interest", 0) or 0
        iv = (s.get("mark_iv") or 0) / 100
        T = parse_expiry_days(parts[1]) / 365.0
        if oi <= 0 or iv <= 0 or T <= 0:
            continue
        g = black_scholes_gamma(price, strike, T, 0.0, iv)
        gex = g * oi * price * price
        total += gex if opt_type == "C" else -gex
    return total


def find_gamma_flip_real(spot, summaries, span=0.20, steps=60):
    """GERCEK gamma flip: fiyat izgarasinda toplam gamma'nin sifiri kestigi seviye.
    (SPX cboe_spx_gex.py gamma_flip() ile ayni mantik.)
    find_flip_point()'ten farki: komsu strike isaretine degil, TOPLAM gamma'ya bakar.
    Doner: flip fiyati veya None (izgara icinde isaret degisimi yoksa)."""
    lo, hi = spot * (1 - span), spot * (1 + span)
    step = (hi - lo) / steps
    prev_p = lo
    prev_g = total_gamma_at(lo, summaries)
    best = None
    for i in range(1, steps + 1):
        p = lo + i * step
        g = total_gamma_at(p, summaries)
        if prev_g * g < 0:  # isaret degisti -> lineer interpolasyon
            cross = prev_p + (p - prev_p) * abs(prev_g) / (abs(prev_g) + abs(g))
            if best is None or abs(cross - spot) < abs(best - spot):
                best = cross
        prev_p, prev_g = p, g
    return round(best, 2) if best else None


def find_hvl_real(gex_nodes):
    """GERCEK HVL: mutlak net GEX'i en buyuk strike (miknatis).
    C4'un mevcut 'hvl' degiskeni bu DEGIL - o 'spota en yakin pozitif dugum'."""
    if not gex_nodes:
        return None
    return max(gex_nodes, key=lambda n: abs(n["net_gex"]))["strike"]


# ── Gamma Regime Analyzer ─────────────────────────────────────────
import datetime as _dt


def funding_manipulation_detector(funding_history, current_rate, lookback=48, threshold=3.0):
    if len(funding_history) < 10:
        return {"signal":"NEUTRAL","z_score":0,"alert":False,"description":"Yeterli veri yok","annualized_pct":current_rate*3*365*100}
    import statistics
    recent = funding_history[-lookback:]
    mean = statistics.mean(recent)
    std = statistics.stdev(recent) if len(recent)>1 else 1e-9
    z = (current_rate - mean)/(std+1e-9)
    if z > threshold:
        return {"signal":"CONTRARIAN_LONG","z_score":round(z,3),"alert":True,"description":f"MANIPULATION: Pozitif spike (z={z:.1f}). Long flush edildi. Kontrarian LONG firsat.","annualized_pct":round(current_rate*3*365*100,2)}
    elif z < -threshold:
        return {"signal":"CONTRARIAN_SHORT","z_score":round(z,3),"alert":True,"description":f"MANIPULATION: Negatif spike (z={z:.1f}). Short flush edildi. Kontrarian SHORT firsat.","annualized_pct":round(current_rate*3*365*100,2)}
    return {"signal":"NEUTRAL","z_score":round(z,3),"alert":False,"description":f"Normal funding. Z={z:.2f}","annualized_pct":round(current_rate*3*365*100,2)}

def carry_arb_calculator(funding_annual_pct, borrow_rate_pct=5.0, fee=0.001):
    net=(funding_annual_pct-borrow_rate_pct)/100-fee
    return {"net_carry_pct":round((funding_annual_pct-borrow_rate_pct),2),"total_return_pct":round(net*100,2),"profitable":net>0,"break_even_funding_pct":round(borrow_rate_pct+fee*100,2),"verdict":"CARRY ARB ACIK" if net>0.08 else "DUSUK GETIRI" if net>0 else "KARLI DEGIL"}

_funding_history = []

def find_flip_point(gex_by_strike):
    nodes = sorted(gex_by_strike.items())
    flip = None
    for i in range(len(nodes)-1):
        if nodes[i][1] < 0 and nodes[i+1][1] > 0:
            flip = (nodes[i][0] + nodes[i+1][0]) / 2
    return flip

def find_neg_pockets(gex_by_strike, spot, threshold=-0.05):
    nodes = sorted(gex_by_strike.items())
    pockets = []
    for strike, gex in nodes:
        if gex < 0 and abs(gex) > abs(threshold):
            pockets.append({"strike": strike, "gex": round(gex/1e6, 2)})
    return sorted(pockets, key=lambda x: x["gex"])[:5]

def find_pos_walls(gex_by_strike, spot, threshold=0.05):
    nodes = sorted(gex_by_strike.items())
    walls = []
    for strike, gex in nodes:
        if gex > 0 and gex > threshold:
            walls.append({"strike": strike, "gex": round(gex/1e6, 2)})
    return sorted(walls, key=lambda x: -x["gex"])[:5]

def calc_max_pain(summaries):
    from collections import defaultdict
    call_oi = defaultdict(float)
    put_oi  = defaultdict(float)
    for s in summaries:
        parts = s.get("instrument_name","").split("-")
        if len(parts) < 4: continue
        try:
            strike = float(parts[2])
            oi = float(s.get("open_interest",0) or 0)
            if parts[3] == "C": call_oi[strike] += oi
            else: put_oi[strike] += oi
        except: continue
    
    strikes = sorted(set(list(call_oi.keys()) + list(put_oi.keys())))
    if not strikes: return None
    
    min_pain = float("inf")
    max_pain_strike = strikes[0]
    for s in strikes:
        call_pain = sum(max(0, s - k) * v for k, v in call_oi.items())
        put_pain  = sum(max(0, k - s) * v for k, v in put_oi.items())
        total = call_pain + put_pain
        if total < min_pain:
            min_pain = total
            max_pain_strike = s
    return max_pain_strike

def get_expiry_info():
    today = _dt.date.today()
    def last_friday(year, month):
        import calendar
        last_day = calendar.monthrange(year, month)[1]
        d = _dt.date(year, month, last_day)
        while d.weekday() != 4:
            d -= _dt.timedelta(days=1)
        return d
    
    expiries = []
    for offset in range(3):
        m = (today.month + offset - 1) % 12 + 1
        y = today.year + (today.month + offset - 1) // 12
        exp = last_friday(y, m)
        if exp >= today:
            expiries.append(exp)
    
    if not expiries: return {}
    
    nearest = expiries[0]
    days_to_expiry = (nearest - today).days
    
    return {
        "nearest_expiry": nearest.strftime("%Y-%m-%d"),
        "days_to_expiry": days_to_expiry,
        "expiry_week": days_to_expiry <= 3,
        "expiry_day": days_to_expiry == 0,
        "expiry_scalar": 0.5 if days_to_expiry <= 3 else 1.0,
    }

def gamma_regime_analysis(spot, flip_point, gex_by_strike):
    if not flip_point or not spot:
        return {"regime": "UNKNOWN", "in_positive": True, "flip_distance_pct": 0}
    
    in_positive = spot > flip_point
    flip_dist = abs(spot - flip_point) / spot * 100
    flip_near = flip_dist < 2.0
    
    neg_nodes = [(k,v) for k,v in gex_by_strike.items() if v < 0]
    nearest_neg = min(neg_nodes, key=lambda x: abs(x[0]-spot), default=None)
    in_neg_pocket = nearest_neg and abs(nearest_neg[0]-spot)/spot < 0.015
    
    pos_nodes = [(k,v) for k,v in gex_by_strike.items() if v > 0 and k > spot]
    nearest_wall = min(pos_nodes, key=lambda x: abs(x[0]-spot), default=None)
    near_pos_wall = nearest_wall and abs(nearest_wall[0]-spot)/spot < 0.03
    
    if in_positive and not flip_near:
        regime = "POSITIVE_GAMMA"
        color = "green"
        total_gex = sum(gex_by_strike.values())/1e6
        desc = f"Pozitif Gamma: Spot {spot:.0f} > HVL {flip_point:.0f}, GEX +{total_gex:.0f}M. Dealer sondurur, LONG bolgesi."
    elif flip_near:
        regime = "FLIP_ZONE"
        color = "orange"
        desc = f"TEHLİKE: Flip noktasına {flip_dist:.1f}% yakın! Yeni trade açma."
    elif in_neg_pocket:
        regime = "NEG_POCKET"
        color = "red"
        desc = f"Negatif gamma cebi! Dealer düşüşü büyütür. Stop genişlet."
    else:
        regime = "NEGATIVE_GAMMA"
        color = "red"
        total_gex2 = sum(gex_by_strike.values())/1e6
        if total_gex2 > 0:
            regime="MIXED_NEGATIVE"
            color="orange"
            desc=f"Gecis: GEX +{total_gex2:.0f}M pozitif ama Spot {spot:.0f} < HVL {flip_point:.0f}. HVL kirilmasini bekle."
        else:
            desc = f"Negatif Gamma: Spot {spot:.0f} < HVL {flip_point:.0f}, GEX {total_gex2:.0f}M. Dealer buyutur, SHORT bolgesi."
    
    return {
        "regime": regime,
        "color": color,
        "description": desc,
        "in_positive": in_positive,
        "flip_point": flip_point,
        "flip_distance_pct": round(flip_dist, 2),
        "flip_near": flip_near,
        "in_neg_pocket": in_neg_pocket,
        "near_pos_wall": near_pos_wall,
        "nearest_wall_strike": nearest_wall[0] if nearest_wall else None,
        "nearest_neg_strike": nearest_neg[0] if nearest_neg else None,
    }

def combine_layer_scalars(funding_s, menthorq_s, max_down=0.10, max_up=0.08):
    delta = (funding_s-1.0) + (menthorq_s-1.0)
    delta = max(-max_down, min(max_up, delta))
    return round(1.0+delta, 4)

def build_menthorq_state(spot, summaries):
    total_call_oi=0.0; total_put_oi=0.0
    weighted_bias=0.0; weighted_count=0.0
    call_wall=None; put_wall=None
    max_call_oi=-1.0; max_put_oi=-1.0
    for s in summaries:
        name=s.get("instrument_name",""); parts=name.split("-")
        if len(parts)<4: continue
        try: strike=float(parts[2])
        except: continue
        opt_type=parts[3]; oi=float(s.get("open_interest",0) or 0)
        if oi<=0: continue
        moneyness=(strike-spot)/spot
        weight=1.0/(1.0+abs(moneyness)*60.0)
        if opt_type=="C":
            total_call_oi+=oi
            if oi>max_call_oi: max_call_oi=oi; call_wall=strike
            weighted_bias+=weight*oi if strike>=spot else 0.25*weight*oi
        else:
            total_put_oi+=oi
            if oi>max_put_oi: max_put_oi=oi; put_wall=strike
            weighted_bias-=weight*oi if strike<=spot else 0.25*weight*oi
        weighted_count+=weight*oi
    total_oi=total_call_oi+total_put_oi
    if total_oi<=0: return {"gamma_z":0.0,"dealer_bias":0.0,"flow_score":0.0,"score":0.0,"scalar":1.0,"regime":"neutral","call_wall":call_wall,"put_wall":put_wall,"pc_ratio":1.0}
    dealer_bias=(total_call_oi-total_put_oi)/total_oi
    wall_conc=0.0
    if max_call_oi>0: wall_conc+=max_call_oi/total_oi
    if max_put_oi>0: wall_conc+=max_put_oi/total_oi
    gamma_z=max(-2.0,min(2.0,(wall_conc-0.15)/0.10))
    flow_score=max(-2.0,min(2.0,weighted_bias/weighted_count if weighted_count else 0))
    dealer_bias=max(-2.0,min(2.0,dealer_bias*2.0))
    score=0.5*gamma_z+0.3*dealer_bias+0.2*flow_score
    if score<=-1.0: scalar,regime=0.85,"stress"
    elif score<=-0.6: scalar,regime=0.95,"cautious"
    elif score<=-0.2: scalar,regime=0.97,"soft_risk_off"
    elif score<0.2: scalar,regime=1.00,"neutral"
    elif score<0.6: scalar,regime=1.02,"firm"
    elif score<0.9: scalar,regime=1.04,"positive"
    elif score<1.2: scalar,regime=1.06,"strong_squeeze"
    else: scalar,regime=1.08,"extreme_squeeze"
    return {"gamma_z":round(gamma_z,4),"dealer_bias":round(dealer_bias,4),"flow_score":round(flow_score,4),"score":round(score,4),"scalar":round(scalar,4),"regime":regime,"call_wall":call_wall,"put_wall":put_wall,"pc_ratio":round(total_put_oi/total_call_oi,3) if total_call_oi>0 else 1.0}


import csv
from pathlib import Path
from datetime import datetime
STATE_LOG = Path("state_history.csv")

def fetch_asset_price(symbol):
    try:
        url = "https://query1.finance.yahoo.com/v8/finance/chart/"+symbol+"?interval=1d&range=90d"
        from urllib.request import urlopen, Request
        req = Request(url, headers={"User-Agent":"gdive/4.0"})
        with urlopen(req, timeout=10) as r:
            import json
            d = json.loads(r.read())
            closes = d["chart"]["result"][0]["indicators"]["quote"][0]["close"]
            return [x for x in closes if x is not None]
    except Exception as e:
        print("[ERR] asset/"+symbol+": "+str(e))
        return None

def fetch_multi_asset():
    assets = {}
    for sym,key in [("BTC-USD","BTC"),("GLD","GLD"),("TLT","TLT")]:
        p = fetch_asset_price(sym)
        if p and len(p)>=20: assets[key]=p
    return assets

def trend_signal(series, fast_n, slow_n):
    if len(series)<slow_n: return 0.0
    fast=sum(series[-fast_n:])/fast_n; slow=sum(series[-slow_n:])/slow_n
    if slow==0: return 0.0
    spread=(fast-slow)/slow; trend=max(min(spread*8.0,1.0),-1.0)
    if abs(spread)<0.015: trend*=0.25
    return float(trend)

def compute_multi_asset_signals(assets, menthorq_scalar=1.0):
    weights={}
    for key,prices in assets.items():
        fn,sn=(15,40) if key=="BTC" else (20,50)
        weights[key]=trend_signal(prices,fn,sn)
    gross=sum(abs(v) for v in weights.values())
    if gross==0: return {"BTC":0.0,"GLD":0.0,"TLT":0.0}
    weights={k:v/gross for k,v in weights.items()}
    if "BTC" in weights:
        weights["BTC"]*=menthorq_scalar
        gross2=sum(abs(v) for v in weights.values())
        if gross2>0: weights={k:v/gross2 for k,v in weights.items()}
    return {k:round(float(v),4) for k,v in weights.items()}

def realized_vol(prices, window=20):
    import math

def compute_vanna(S, K, T, r, sigma):
    """Vanna = dDelta/dSigma = dVega/dS"""
    if T<=0 or sigma<=0: return 0.0
    try:
        d1=(math.log(S/K)+(r+0.5*sigma**2)*T)/(sigma*math.sqrt(T))
        d2=d1-sigma*math.sqrt(T)
        nd1=math.exp(-0.5*d1**2)/math.sqrt(2*math.pi)
        return -nd1*d2/sigma
    except: return 0.0

def compute_charm(S, K, T, r, sigma, opt_type="C"):
    """Charm = dDelta/dT (zaman gecince delta degisimi)"""
    if T<=0 or sigma<=0: return 0.0
    try:
        d1=(math.log(S/K)+(r+0.5*sigma**2)*T)/(sigma*math.sqrt(T))
        d2=d1-sigma*math.sqrt(T)
        nd1=math.exp(-0.5*d1**2)/math.sqrt(2*math.pi)
        charm=-nd1*(2*r*T-d2*sigma*math.sqrt(T))/(2*T*sigma*math.sqrt(T))
        return charm if opt_type=="C" else -charm
    except: return 0.0

def calc_vanna_charm_gex(summaries, spot, r=0.05):
    """
    Tum opsiyonlar icin Vanna + Charm GEX hesapla
    Net Dealer Flow = GEX + Vanna_GEX + Charm_GEX
    """
    import time as _t
    vanna_gex = 0.0
    charm_gex = 0.0
    now_ms = _t.time() * 1000

    for s in summaries:
        try:
            parts = s.get("instrument_name","").split("-")
            if len(parts) < 4: continue
            K = float(parts[2])
            opt_type = parts[3]  # C or P
            exp_ms = float(s.get("expiration_timestamp", 0))
            T = max((exp_ms - now_ms) / (365*24*3600*1000), 0.001)
            iv = float(s.get("mark_iv") or s.get("ask_iv") or 50) / 100
            oi = float(s.get("open_interest") or 0)
            gamma = float(s.get("greeks",{}).get("gamma",0)) if s.get("greeks") else 0.0

            vanna = compute_vanna(spot, K, T, r, iv)
            charm = compute_charm(spot, K, T, r, iv, opt_type)

            # Dealer pozisyonu: call satar, put alir
            dealer_sign = -1 if opt_type=="C" else 1

            # Vanna GEX: IV degisimine duyarlilik
            vanna_gex += dealer_sign * vanna * oi * spot * spot / 1e6

            # Charm GEX: Zaman gecince olusan pin cekimi
            charm_gex += dealer_sign * charm * oi * spot / 1e6

        except: continue

    dsigma_dS = -0.0001  # BTC tipik: spot $1K duser IV ~%0.01 artar
    shadow_adjustment = vanna_gex * dsigma_dS * spot

    return {
        "vanna_gex_m": round(vanna_gex, 2),
        "charm_gex_m": round(charm_gex, 2),
        "shadow_adj_m": round(shadow_adjustment, 2),
        "net_dealer_flow_m": round(vanna_gex + charm_gex, 2),
    }

def fetch_funding_rate():
    """Deribit perp funding rate cek"""
    import urllib.request, json as _j
    try:
        import time as _t
        now = int(_t.time()*1000)
        url = f"https://www.deribit.com/api/v2/public/get_funding_rate_value?instrument_name=BTC-PERPETUAL&start_timestamp={now-3600000}&end_timestamp={now}"
        req = urllib.request.Request(url, headers={"User-Agent":"gdive/1.0"})
        with urllib.request.urlopen(req, timeout=8) as r:
            data = _j.loads(r.read())
        result = data.get("result", 0)
        if isinstance(result, dict):
            rate_8h = float(result.get("current_interest", 0) or 0)
        else:
            rate_8h = float(result or 0)
        annual = rate_8h * 3 * 365 * 100
        print(f"[FUNDING] rate_8h={rate_8h:.8f} annual={annual:.2f}%")
        return {"rate_8h": round(rate_8h * 100, 6), "annual_pct": round(annual, 4), "bias": "LONG" if rate_8h > 0 else "SHORT" if rate_8h < 0 else "NEUTRAL"}
    except Exception as e:
        print(f"[FUNDING] Hata: {e}")
        return {"rate_8h": 0.0, "annual_pct": 0.0, "bias": "NEUTRAL"}

def fetch_binance_closes(days=32):
    """Deribit BTC index fiyatindan son 32 gunluk kapanislari hesapla"""
    import urllib.request, json as _j, time as _t
    try:
        # Deribit BTC index OHLCV - 1 gunluk
        now = int(_t.time()*1000)
        start = now - days*24*3600*1000
        url = f"https://www.deribit.com/api/v2/public/get_tradingview_chart_data?instrument_name=BTC-PERPETUAL&resolution=1D&start_timestamp={start}&end_timestamp={now}"
        req = urllib.request.Request(url, headers={"User-Agent":"gdive/1.0"})
        with urllib.request.urlopen(req, timeout=10) as r:
            data = _j.loads(r.read())
        closes = data.get("result",{}).get("close",[])
        if closes:
            return [float(x) for x in closes]
        return []
    except Exception as e:
        print(f"[RV] Deribit OHLCV hatasi: {e}")
        return []

def fetch_taker_flow_gex(spot):
    """
    Taker flow bazlı GEX — deribit_flow_fetcher.py (Glassnode metodolojisi).
    Near-ATM (±%5) ve geniş (±%25) ayrımı, call+put her ikisi işleniyor.
    """
    try:
        import sys, os
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from deribit_flow_fetcher import DeribitFlowFetcher
        fetcher = DeribitFlowFetcher(currency="BTC")
        
        # Son 5 dakika taker flow
        since_ms = int((time.time() - 300) * 1000)
        flow = fetcher.fetch_trade_flow_increment(since_ms)
        oi_raw = fetcher.fetch_oi_weighted_put_delta()
        oi_delta = oi_raw if isinstance(oi_raw, dict) else {}
        
        near_atm = flow.get("near_atm_flow", {}) if isinstance(flow, dict) else {}
        near_atm = near_atm if isinstance(near_atm, dict) else {}  # 6 Ara: dusuk hacim float gelmesine guard
        broad = flow.get("broad_flow", {}) if isinstance(flow, dict) else {}
        broad = broad if isinstance(broad, dict) else {}  # 6 Ara: dusuk hacim float gelmesine guard
        
        net_near = near_atm.get("net_taker_usd", 0)
        net_broad = broad.get("net_taker_usd", 0)
        
        if net_near > 1000:
            dealer_dir = "SHORT_GAMMA"
            signal = "BEARISH"
        elif net_near < -1000:
            dealer_dir = "LONG_GAMMA"
            signal = "BULLISH"
        else:
            dealer_dir = "NEUTRAL"
            signal = "NÖTR"
        
        total = broad.get("total_volume_usd", 1)
        flow_ratio = round(net_broad / total, 3) if total else 0
        
        call_buy = near_atm.get("call_taker_buy_usd", 0)
        put_buy = near_atm.get("put_taker_buy_usd", 0)
        cp_ratio = round(call_buy / put_buy, 2) if put_buy > 100 else 1.0
        
        return {
            "taker_buy_volume_usd": round(near_atm.get("taker_buy_usd", 0), 0),
            "taker_sell_volume_usd": round(near_atm.get("taker_sell_usd", 0), 0),
            "net_taker_flow_usd": round(net_near, 0),
            "net_broad_flow_usd": round(net_broad, 0),
            "flow_ratio": flow_ratio,
            "dealer_direction": dealer_dir,
            "flow_gex_signal": signal,
            "call_put_taker_ratio": cp_ratio,
            "near_atm_net_gamma": oi_delta.get("near_atm_net_gamma", 0),
            "oi_weighted_put_delta": oi_delta.get("oi_weighted_put_delta", 0),
            "trade_count": flow.get("n_trades_total", 0),  # [16 Ara fix: fetcher v2 return key "n_trades_total" - eski "trade_count" bulunamiyordu, default 0 yaziliyordu]
            "source": "deribit_flow_fetcher_v2"
        }
    except Exception as e:
        print(f"[ERR] taker_flow_gex (flow_fetcher): {e}")
        # Fallback: basit versiyon
    try:
        # Son BTC opsiyonlarındaki taker akışı
        result = deribit_get("get_last_trades_by_currency", {
            "currency": "BTC",
            "kind": "option",
            "count": 100
        })
        if not result or "trades" not in result:
            return {"taker_buy_volume": 0, "taker_sell_volume": 0,
                    "net_taker_flow": 0, "dealer_direction": "NEUTRAL",
                    "flow_gex_signal": "NÖTR"}

        trades = result["trades"]
        taker_buy_usd = 0.0   # Taker alım → dealer short gamma
        taker_sell_usd = 0.0  # Taker satım → dealer long gamma
        call_taker_buy = 0.0
        put_taker_buy = 0.0

        for t in trades:
            instrument = t.get("instrument_name", "")
            direction = t.get("direction", "")
            price = t.get("price", 0)
            amount = t.get("amount", 0)
            notional = price * amount * spot / 100  # USD notional

            is_call = instrument.endswith("-C")
            is_put = instrument.endswith("-P")

            if direction == "buy":
                taker_buy_usd += notional
                if is_call: call_taker_buy += notional
                if is_put: put_taker_buy += notional
            else:
                taker_sell_usd += notional

        net_flow = taker_buy_usd - taker_sell_usd
        total = taker_buy_usd + taker_sell_usd
        flow_ratio = net_flow / total if total > 0 else 0

        # Dealer yön tespiti
        if flow_ratio > 0.2:
            dealer_dir = "SHORT_GAMMA"   # Taker alımı → dealer short
            signal = "BEARISH"           # Dealer vol büyütür
        elif flow_ratio < -0.2:
            dealer_dir = "LONG_GAMMA"    # Taker satımı → dealer long
            signal = "BULLISH"           # Dealer vol söndürür
        else:
            dealer_dir = "NEUTRAL"
            signal = "NÖTR"

        # Call vs Put taker oranı
        call_put_taker = round(call_taker_buy / put_taker_buy, 2) if put_taker_buy > 0 else 1.0

        return {
            "taker_buy_volume_usd": round(taker_buy_usd, 0),
            "taker_sell_volume_usd": round(taker_sell_usd, 0),
            "net_taker_flow_usd": round(net_flow, 0),
            "flow_ratio": round(flow_ratio, 3),
            "dealer_direction": dealer_dir,
            "flow_gex_signal": signal,
            "call_put_taker_ratio": call_put_taker,
            "trade_count": len(trades)
        }
    except Exception as e:
        print(f"[ERR] taker_flow_gex: {e}")
        return {"taker_buy_volume_usd": 0, "taker_sell_volume_usd": 0,
                "net_taker_flow_usd": 0, "flow_ratio": 0,
                "dealer_direction": "NEUTRAL", "flow_gex_signal": "NÖTR",
                "call_put_taker_ratio": 1.0, "trade_count": 0,
                "source": "fallback_simple"}


def fetch_4h_closes_deribit(bars=60):
    """Deribit BTC-PERPETUAL 4H closes — Pyramid Katman 3 için.
    Deribit resolution=240 desteklemediği için 1H çekip 4'er grupluyoruz."""
    import urllib.request, json as _j, time as _t
    try:
        now = int(_t.time() * 1000)
        hours_needed = bars * 4  # her 4H bar = 4 x 1H
        start = now - hours_needed * 3600 * 1000
        url = (f"https://www.deribit.com/api/v2/public/get_tradingview_chart_data"
               f"?instrument_name=BTC-PERPETUAL&resolution=60"
               f"&start_timestamp={start}&end_timestamp={now}")
        req = urllib.request.Request(url, headers={"User-Agent": "gdive/1.0"})
        with urllib.request.urlopen(req, timeout=10) as r:
            data = _j.loads(r.read())
        ticks = data.get("result", {}).get("ticks", [])
        closes_1h = data.get("result", {}).get("close", [])
        if not closes_1h or not ticks or len(closes_1h) != len(ticks):
            return None

        # Her tick'in 4H slot'unu hesapla (UTC 4H bar başlangıçları)
        # 4H bar boundary: hour % 4 == 0 (0, 4, 8, 12, 16, 20)
        from collections import OrderedDict
        slots = OrderedDict()
        for t_ms, c in zip(ticks, closes_1h):
            slot = (t_ms // (4 * 3600 * 1000)) * (4 * 3600 * 1000)
            slots[slot] = c  # her slot'un son closing'i (en sondaki 1H bar)

        result = list(slots.values())
        return result if result else None
    except Exception as e:
        print(f"[pyramid] 4H closes hatasi: {e}")
        return None


def calc_realized_vol(closes, window=30):
    """Binance OHLCV kapanış fiyatlarından gerçek RV hesapla"""
    if not closes or len(closes) < window + 1:
        return 68.0  # fallback
    try:
        import math as _m
        recent = closes[-(window+1):]
        log_returns = [_m.log(recent[i]/recent[i-1]) for i in range(1,len(recent))]
        mean = sum(log_returns)/len(log_returns)
        variance = sum((r-mean)**2 for r in log_returns)/len(log_returns)
        daily_vol = _m.sqrt(variance)
        annual_vol = daily_vol * _m.sqrt(365) * 100
        return round(annual_vol, 2)
    except:
        return 68.0
try:
    from options_surface import compute_surface as _compute_surface
    SURFACE_OK = True
except Exception as _se:
    print(f'[surface] import hatasi (yutuldu): {_se}')
    _compute_surface = lambda: None
    SURFACE_OK = False

TALEB_OK = False  # [TALEB disabled 16 Ara 2026 - log pollution, direction_correct %21.6 kalibre kirik, module in-place, shadow log short-circuit sayesinde olu]

def dynamic_vol_target(weights, realized, target_vol=0.20, posture="RISK_ON"):
    mults={"RISK_ON":1.0,"RISK_NEUTRAL":0.75,"RISK_OFF":0.5}
    mult=mults.get(posture,1.0)
    if not realized or realized<=0: return weights
    scale=min((target_vol/realized)*mult,1.5)
    return {k:round(v*scale,4) for k,v in weights.items()}

def apply_execution_costs(weights, prev_weights, fee=0.0002):
    return {k:round(float(v)-abs(float(v)-float(prev_weights.get(k,0)))*fee,4) for k,v in weights.items()}

def append_state_log(data):
    header=["timestamp","spot","gamma_z","dealer_bias","flow_score","score","scalar","final_scalar","btc_weight","gld_weight","tlt_weight","regime","menthorq_regime"]
    write_header=not STATE_LOG.exists()
    try:
        with open(STATE_LOG,"a",newline="") as f:
            w=csv.writer(f)
            if write_header: w.writerow(header)
            mq=data.get("menthorq",{}); lb=data.get("layer_budget",{}); ma=data.get("multi_asset",{}).get("weights",{})
            w.writerow([datetime.utcnow().isoformat(),data.get("spot"),mq.get("gamma_z"),mq.get("dealer_bias"),mq.get("flow_score"),mq.get("score"),mq.get("scalar"),lb.get("final_scalar"),ma.get("BTC"),ma.get("GLD"),ma.get("TLT"),data.get("regime"),mq.get("regime")])
    except Exception as e: print("[ERR] log:",e)

def read_state_log(n=200):
    if not STATE_LOG.exists(): return []
    rows=[]
    try:
        with open(STATE_LOG,"r") as f:
            reader=csv.DictReader(f)
            for row in reader: rows.append(row)
    except: pass
    return rows[-n:]

_prev_weights_ma = {}

def _fetch_last_option_note():
    """Supabase option_notes son satırının text'ini çek (Katman 4 için)."""
    import os, urllib.request, json as _json
    url = os.environ.get("SUPABASE_URL", "")
    key = os.environ.get("SUPABASE_KEY", "")
    if not (url and key):
        return None
    try:
        key.encode("latin-1")
        url.encode("latin-1")
    except UnicodeEncodeError:
        print("[pyramid] SUPABASE_URL/KEY non-ASCII karakter içeriyor, atlandı")
        return None
    try:
        req = urllib.request.Request(
            f"{url}/rest/v1/option_notes?order=id.desc&limit=1&select=text",
            headers={"apikey": key, "Authorization": f"Bearer {key}"}
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            rows = _json.loads(resp.read().decode("utf-8"))
        return rows[0].get("text") if rows else None
    except Exception as e:
        print(f"[pyramid] option_note fetch hatasi: {e}")
        return None


def _compute_pyramid_state(data):
    """Karar Piramidi backend hesabı. Frontend buildDecisionLayers ile uyumlu."""
    try:
        closes_4h = fetch_4h_closes_deribit(bars=60)
        # 4H bar yerine daily kullanıyorsa, en azından son 30+ değer var
        last_note = _fetch_last_option_note()
        result = _compute_pyramid(data, closes_4h=closes_4h, last_note_text=last_note)
        return result
    except Exception as e:
        print(f"[pyramid] hata: {e}")
        return None


def _compute_flip_zone(spot, hvl):
    """Flip-zone v1: yön-agnostik ATR-relative hesap. Frontend pyramid yönüne göre override eder."""
    try:
        if not spot or not hvl:
            return None
        atr = fetch_atr_4h("BTCUSDT", period=14)
        result = evaluate_flip_zone(
            spot=spot,
            flip_price=hvl,
            pyramid_direction="neutral",
            atr_pct=atr
        )
        return flip_zone_to_dict(result)
    except Exception as e:
        print(f"[flip_zone] hata: {e}")
        return None


def build_data():
    print("[INFO] Fetching Deribit data...")
    t0 = time.time()

    spot = fetch_spot()
    if not spot:
        print("[ERR] Spot fetch failed")
        return None

    summaries = fetch_book_summary()
    if not summaries:
        print("[ERR] Book summary failed")
        return None

    print(f"[INFO] Spot: {spot:.0f}, Options: {len(summaries)}")
    expiry_info = get_expiry_info()
    max_pain = calc_max_pain(summaries)
    assets = fetch_multi_asset()
    ma_weights = compute_multi_asset_signals(assets, 1.0)
    btc_prices = assets.get("BTC",[])
    rvol = realized_vol(btc_prices) if btc_prices else 0.25
    posture = "RISK_ON" if True else "RISK_OFF"
    ma_weights = dynamic_vol_target(ma_weights, rvol, 0.20, posture)
    ma_weights = apply_execution_costs(ma_weights, _prev_weights_ma)

    mq = build_menthorq_state(spot, summaries)
    gex_nodes = calc_gex(spot, summaries)
    total_net_gex = round(sum(n["net_gex"] for n in gex_nodes), 2)
    pos_nodes = sorted([n for n in gex_nodes if n["net_gex"] > 0], key=lambda x: -x["net_gex"])[:6]
    neg_nodes = sorted([n for n in gex_nodes if n["net_gex"] < 0], key=lambda x: x["net_gex"])[:6]

    call_walls = [n["strike"] for n in pos_nodes[:4]]
    put_walls  = [n["strike"] for n in neg_nodes[:4]]

    hvl = spot
    sorted_gex = sorted(gex_nodes, key=lambda x: x["strike"])
    for i in range(len(sorted_gex)-1):
        if sorted_gex[i]["net_gex"] * sorted_gex[i+1]["net_gex"] < 0:
            if abs(sorted_gex[i]["strike"] - spot) < abs(hvl - spot):
                hvl = sorted_gex[i]["strike"]
    if hvl == spot and pos_nodes:
        hvl = min(pos_nodes, key=lambda x: abs(x["strike"]-spot))["strike"]

    flip_point = find_flip_point(mq["gex_by_strike"]) if mq.get("gex_by_strike") else hvl
    neg_pockets = find_neg_pockets(mq.get("gex_by_strike",{}), spot)
    pos_walls_data = find_pos_walls(mq.get("gex_by_strike",{}), spot)
    gamma_regime_info = gamma_regime_analysis(spot, flip_point, mq.get("gex_by_strike",{}))

    # --- OBSERVE-ONLY (18 Tem 2026): gercek flip/HVL olcumu. TRADE AKISINA DOKUNMAZ. ---
    # Mevcut flip_point/hvl bozuk: build_menthorq_state gex_by_strike dondurmuyor ->
    # find_flip_point olu kod -> flip_point=hvl; ayrica hvl dongusu de olu (hvl=spot
    # baslangici yuzunden) -> hvl = "spota en yakin pozitif dugum" -> spot>hvl ile
    # flip_near TAUTOLOJI -> LONG matematiksel olarak imkansiz (13/13 SHORT).
    # Burada gercegini HESAPLIYOR ama KULLANMIYORUZ; 20-30 ornek birikince karsilastirilacak.
    try:
        _fp_real = find_gamma_flip_real(spot, summaries)
        _hvl_real = find_hvl_real(gex_nodes)
        gamma_regime_info["flip_point_real"] = _fp_real
        gamma_regime_info["hvl_real"] = _hvl_real
        if _fp_real:
            _fd_real = abs(spot - _fp_real) / spot * 100
            gamma_regime_info["flip_dist_real_pct"] = round(_fd_real, 2)
            gamma_regime_info["flip_near_real"] = _fd_real < 2.0
            gamma_regime_info["in_positive_real"] = spot > _fp_real
        else:
            gamma_regime_info["flip_dist_real_pct"] = None
            gamma_regime_info["flip_near_real"] = None
            gamma_regime_info["in_positive_real"] = None
        # long_ok_real = gercek flip'in RAHATCA ustunde (pozitif gamma bolgesi).
        # DIKKAT: hvl_real'i kapi olarak KULLANMA - o bir MIKNATIS (en buyuk mutlak GEX),
        # yon filtresi degil. Eski koddaki "spot > hvl" bozuk semantikti (hvl aslinda
        # flip'ti). Gercek ayrisimda flip = rejim siniri, HVL = hedef/miknatis.
        gamma_regime_info["long_ok_real"] = bool(
            _fp_real and spot > _fp_real and abs(spot - _fp_real) / spot * 100 >= 2.0
        )
    except Exception as _e:
        print(f"[REALFLIP] hata: {_e}")
    call_resistance = call_walls[0] if call_walls else round(spot * 1.1 / 1000) * 1000
    put_support     = put_walls[0]  if put_walls  else round(spot * 0.9 / 1000) * 1000

    term_ivs = fetch_term_structure(spot, summaries)
    front_iv = term_ivs[0]["iv"] if term_ivs else 55.0
    back_iv  = term_ivs[-1]["iv"] if len(term_ivs) > 1 else 50.0
    term_shape = "CONTANGO" if back_iv > front_iv else "BACKWARDATION"

    iv_rank = min(round(front_iv / 1.2, 1), 100)

    call_oi = sum(s.get("open_interest", 0) or 0 for s in summaries if s.get("instrument_name", "").endswith("-C"))
    put_oi  = sum(s.get("open_interest", 0) or 0 for s in summaries if s.get("instrument_name", "").endswith("-P"))
    pc_ratio = round(put_oi / call_oi, 3) if call_oi > 0 else 1.0

    # OI data katmani (unique signal research, 4 Kas deploy, 6 Kas fix: default None + empty response log)
    _perp_oi = None
    _perp_mark = None
    _perp_funding_8h = None
    try:
        _perp_r = deribit_get("get_book_summary_by_instrument", {"instrument_name": "BTC-PERPETUAL"})
        if _perp_r and len(_perp_r) > 0:
            _perp_oi = float(_perp_r[0].get("open_interest", 0) or 0)
            _perp_mark = float(_perp_r[0].get("mark_price", 0) or 0)
            _perp_funding_8h = float(_perp_r[0].get("funding_8h", 0) or 0)
        else:
            print(f"[OI_DATA] perp fetch: empty/null response (silent fail)")
    except Exception as _e:
        print(f"[OI_DATA] perp fetch hata: {_e}")
    _total_opt_oi_usd = sum(float(s.get("open_interest", 0) or 0) for s in summaries) * spot
    oi_data_blob = {
        "perp_oi_btc": round(_perp_oi, 2) if _perp_oi else None,
        "perp_mark": round(_perp_mark, 2) if _perp_mark else None,
        "perp_funding_8h": _perp_funding_8h,
        "spot_perp_spread_pct": round((_perp_mark - spot) / spot * 100, 4) if (_perp_mark and _perp_mark > 0 and spot > 0) else None,
        "call_oi_btc": round(call_oi, 2),
        "put_oi_btc": round(put_oi, 2),
        "total_opt_oi_usd": round(_total_opt_oi_usd, 0),
        "pc_ratio_oi": pc_ratio
    }

    gamma_regime = "LONG_GAMMA" if spot > flip_point else ("TRANSITION" if abs(spot-flip_point)/max(spot,1)<0.02 else "SHORT_GAMMA")
    if total_net_gex > 0 and front_iv < 60:
        regime = "IDEAL_LONG" if spot > hvl else "BULLISH_HIGH_VOL"
    elif total_net_gex > 0 and front_iv >= 60:
        regime = "BULLISH_HIGH_VOL"
    elif total_net_gex < 0 and front_iv >= 60:
        regime = "BEARISH_VOLATILE"
    elif total_net_gex < 0:
        regime = "BEARISH_LOW_VOL"
    else:
        regime = "NEUTRAL"

    long_ok  = regime in ("IDEAL_LONG", "BULLISH_HIGH_VOL") and spot > hvl
    short_ok = regime in ("BEARISH_VOLATILE", "BEARISH_LOW_VOL") and spot < hvl

    option_score  = 5 if long_ok else (4 if total_net_gex > 0 else 2)
    vol_score     = 4 if front_iv > 50 else (3 if front_iv > 35 else 2)
    momentum_score = 4 if spot > hvl else 2

    # Funding manipulation
    _funding_history.append(mq.get("funding_rate", 0))
    if len(_funding_history) > 96: _funding_history[:] = _funding_history[-96:]
    funding_manip = funding_manipulation_detector(_funding_history, mq.get("funding_rate", 0))
    carry_arb = carry_arb_calculator(funding_manip.get("annualized_pct", 0))

    # Taker Flow GEX (arxiv bulgusuna göre OI bazlı GEX'ten %30 daha iyi)
    taker_flow = fetch_taker_flow_gex(spot)
    print(f"[INFO] Taker Flow: {taker_flow.get('flow_gex_signal')} | Dealer: {taker_flow.get('dealer_direction')} | Ratio: {taker_flow.get('flow_ratio')}")

    elapsed = round(time.time() - t0, 1)
    print(f"[INFO] Done in {elapsed}s — GEX: {total_net_gex}M, IV: {front_iv}%, Regime: {regime}")

    return {
        "spot": round(spot, 0),
        "ts": time.strftime("%Y-%m-%d %H:%M UTC"),
        "total_net_gex": total_net_gex,
        "put_support": round(put_support / 500) * 500,
        "call_resistance": round(call_resistance / 500) * 500,
        "hvl": round(hvl / 500) * 500,
        "put_support_0dte": round(put_support * 1.01 / 250) * 250,
        "call_resistance_0dte": round(call_resistance * 0.99 / 250) * 250,
        "front_iv": round(front_iv, 2),
        "iv_rank": round(iv_rank, 2),
        "term_shape": term_shape,
        "pc_ratio": pc_ratio,
        "hv_30d": calc_realized_vol(fetch_binance_closes()),
        "funding_rate": fetch_funding_rate(),
        "vanna_charm": calc_vanna_charm_gex(summaries, spot),
        "option_score": option_score,
        "vol_score": vol_score,
        "momentum_score": momentum_score,
        "gamma_regime": gamma_regime,
        "regime": regime,
        "long_ok": long_ok,
        "short_ok": short_ok,
        "term_ivs": term_ivs,
        "oi_data": oi_data_blob,
        "surface_data": _compute_surface() if SURFACE_OK else None,
        "call_walls": call_walls,
        "put_walls": put_walls,
        "pos_gex_nodes": pos_nodes,
        "neg_gex_nodes": neg_nodes,
        "n_contracts": len(summaries),
        "menthorq": {"gamma_z":mq["gamma_z"],"dealer_bias":mq["dealer_bias"],"flow_score":mq["flow_score"],"scalar":mq["scalar"],"regime":mq["regime"],"score":mq["score"],"wall_adj":0.0},
        "funding": {"score":0,"scalar":1.0,"regime":"neutral"},
        "layer_budget": {"final_scalar":round(mq["scalar"],4),"menthorq_scalar":mq["scalar"],"funding_scalar":1.0},
        "multi_asset": {"weights": ma_weights, "realized_vol": round(rvol,4) if rvol else 0, "posture": posture, "vol_target": 0.20},
        "gamma_analysis": gamma_regime_info,
        "neg_pockets": neg_pockets,
        "pos_walls_list": pos_walls_data,
        "flip_point": flip_point,
        "max_pain": max_pain,
        "expiry": expiry_info,
        "funding_manipulation": funding_manip,
        "carry_arb": carry_arb,
        "taleb": (compute_taleb_metrics(
        options_data=[{"strike":float(s.get("instrument_name","0-0-0-C").split("-")[2]) if len(s.get("instrument_name","").split("-"))>2 else 80000,
                       "expiry_days":max(1,(float(s.get("expiration_timestamp",0))-__import__("time").time()*1000)/86400000),
                       "oi_btc":float(s.get("open_interest",0)),
                       "type":s.get("instrument_name","C").split("-")[-1] if s.get("instrument_name") else "C",
                       "iv":float(s.get("mark_iv") or 50),
                       "gamma":float((s.get("greeks") or {}).get("gamma",0.001))}
                      for s in summaries if len(s.get("instrument_name","").split("-"))>=4],
        spot=spot,
        atm_iv=(min(term_ivs, key=lambda t: abs(t.get("days",999)-7.0))["iv"] if term_ivs else (front_iv if front_iv else 50.0)),
        rv_7g=calc_realized_vol(fetch_binance_closes()) or 60.0,
        net_gamma=(total_net_gex or 0)/1e6,
        max_pain=max_pain or spot,
        expiry_days=(expiry_info or {}).get("days_to_expiry",30) if expiry_info else 30,
        front_oi_usd=sum(float(s.get("open_interest",0)) for s in summaries[:50])*spot,
        total_oi_usd=sum(float(s.get("open_interest",0)) for s in summaries)*spot,
    ) if TALEB_OK else None), "flip_zone": _compute_flip_zone(spot, hvl), "_source": "deribit_live",
        "taker_flow": taker_flow,
        "_elapsed": elapsed,
    }


# ── Server-Side Trade Management ──────────────────────────────────
TRADES_FILE = "/tmp/gdive_trades.json"

def load_trades_from_disk():
    try:
        if os.path.exists(TRADES_FILE):
            return json.load(open(TRADES_FILE))
        return []
    except:
        return []

def save_trades_to_disk(trades):
    try:
        json.dump(trades, open(TRADES_FILE, "w"))
    except Exception as e:
        print(f"[ERR] Trade save: {e}")

def load_trades():
    return load_trades_from_disk()

def save_trades(trades):
    save_trades_to_disk(trades)

def check_and_manage_trades(data):
    if not data or data.get("_source") != "deribit_live": return
    trades = load_trades()
    if not trades: return
    spot = data["spot"]
    regime = data["regime"]
    gex = data["total_net_gex"]
    hvl = data["hvl"]
    bullish = regime in ("IDEAL_LONG","BULLISH_HIGH_VOL") and spot > hvl and gex > 0
    bearish = regime in ("BEARISH_VOLATILE","BEARISH_LOW_VOL","HIGH_RISK") and spot < hvl and gex < 0
    changed = False
    updated = []
    for t in trades:
        if t["status"] != "OPEN":
            updated.append(t)
            continue
        from datetime import datetime
        now = datetime.utcnow().isoformat()[:16].replace("T"," ")
        if t["dir"] == "LONG":
            if spot <= t["stop"]:
                pnl = round((t["stop"]-t["entry"])*t["size"], 2)
                rr = -1.0
                t.update({"status":"CLOSED","exitPrice":t["stop"],"exitDate":now,"pnl":pnl,"rr":rr,"notes":(t.get("notes",""))+" | STOP"})
                changed = True
            elif bearish:
                pnl = round((spot-t["entry"])*t["size"], 2)
                rr = round((spot-t["entry"])/(t["entry"]-t["stop"]),2) if t["entry"]!=t["stop"] else 0
                t.update({"status":"CLOSED","exitPrice":spot,"exitDate":now,"pnl":pnl,"rr":rr,"notes":(t.get("notes",""))+" | Rejim SHORT"})
                changed = True
            elif spot >= t["tp"] and not t.get("partialClosed"):
                half = round(t["size"]/2, 4)
                halfPnl = round((t["tp"]-t["entry"])*half, 2)
                if bullish:
                    call_walls = data.get("call_walls",[])
                    nextTP = next((w for w in sorted(call_walls) if w > t["tp"]), t["tp"]*1.03)
                    t.update({"size":half,"partialClosed":True,"partialPnl":halfPnl,"tp":nextTP,"notes":(t.get("notes",""))+f" | %50 @ {t['tp']}"})
                else:
                    pnl = round((t["tp"]-t["entry"])*t["size"], 2)
                    rr = round((t["tp"]-t["entry"])/(t["entry"]-t["stop"]),2) if t["entry"]!=t["stop"] else 0
                    t.update({"status":"CLOSED","exitPrice":t["tp"],"exitDate":now,"pnl":pnl,"rr":rr,"notes":(t.get("notes",""))+" | TP"})
                changed = True
        elif t["dir"] == "SHORT":
            if spot >= t["stop"]:
                pnl = round((t["entry"]-t["stop"])*t["size"], 2)
                t.update({"status":"CLOSED","exitPrice":t["stop"],"exitDate":now,"pnl":pnl,"rr":-1.0,"notes":(t.get("notes",""))+" | STOP"})
                changed = True
            elif bullish:
                pnl = round((t["entry"]-spot)*t["size"], 2)
                rr = round((t["entry"]-spot)/(t["stop"]-t["entry"]),2) if t["entry"]!=t["stop"] else 0
                t.update({"status":"CLOSED","exitPrice":spot,"exitDate":now,"pnl":pnl,"rr":rr,"notes":(t.get("notes",""))+" | Rejim LONG"})
                changed = True
            elif spot <= t["tp"] and not t.get("partialClosed"):
                half = round(t["size"]/2, 4)
                halfPnl = round((t["entry"]-t["tp"])*half, 2)
                if bearish:
                    put_walls = data.get("put_walls",[])
                    nextTP = next((w for w in sorted(put_walls,reverse=True) if w < t["tp"]), t["tp"]*0.97)
                    t.update({"size":half,"partialClosed":True,"partialPnl":halfPnl,"tp":nextTP,"notes":(t.get("notes",""))+f" | %50 @ {t['tp']}"})
                else:
                    pnl = round((t["entry"]-t["tp"])*t["size"], 2)
                    rr = round((t["entry"]-t["tp"])/(t["stop"]-t["entry"]),2) if t["entry"]!=t["stop"] else 0
                    t.update({"status":"CLOSED","exitPrice":t["tp"],"exitDate":now,"pnl":pnl,"rr":rr,"notes":(t.get("notes",""))+" | TP"})
                changed = True
        updated.append(t)
    if changed:
        save_trades(updated)
    today = __import__("datetime").date.today().isoformat()
    has_open = any(t["status"]=="OPEN" and t.get("date","").startswith(today) for t in updated)
    if not has_open:
        final_scalar = data.get("layer_budget",{}).get("final_scalar",1.0)
        risk = 10000 * 0.02 * 2 * final_scalar
        if bullish:
            entry=spot; stop=data["put_support"]; tp=data["call_resistance"]
            size=round(risk/abs(entry-stop),4) if entry!=stop else 0.001
            trade={"id":int(time.time()*1000),"date":__import__("datetime").datetime.utcnow().isoformat()[:16].replace("T"," "),"dir":"LONG","entry":entry,"stop":stop,"tp":tp,"size":size,"regime":regime,"signal":"Server·Auto·LONG·scalar"+str(final_scalar),"notes":f"Auto LONG. GEX:{gex}M scalar:{final_scalar}","status":"OPEN","pnl":None,"rr":None,"exitPrice":None,"exitDate":None,"partialClosed":False}
            updated.append(trade)
            save_trades(updated)
        elif bearish:
            entry=spot; stop=data["call_resistance"]; tp=data["put_support"]
            size=round(risk/abs(entry-stop),4) if entry!=stop else 0.001
            trade={"id":int(time.time()*1000),"date":__import__("datetime").datetime.utcnow().isoformat()[:16].replace("T"," "),"dir":"SHORT","entry":entry,"stop":stop,"tp":tp,"size":size,"regime":regime,"signal":"Server·Auto·SHORT·scalar"+str(final_scalar),"notes":f"Auto SHORT. GEX:{gex}M scalar:{final_scalar}","status":"OPEN","pnl":None,"rr":None,"exitPrice":None,"exitDate":None,"partialClosed":False}
            updated.append(trade)
            save_trades(updated)


# ── Cache ──────────────────────────────────────────────────────────
cache = {"data": None, "ts": 0, "lock": threading.Lock()}

def get_data():
    with cache["lock"]:
        now = time.time()
        if cache["data"] is None or (now - cache["ts"]) > CACHE_TTL:
            d = build_data()
            if d:
                cache["data"] = d
                cache["ts"] = now
        if cache["data"]: check_and_manage_trades(cache["data"])
        return cache["data"]

# ── HTTP Server ────────────────────────────────────────────────────
class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def send_json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", len(body))
        self.end_headers()
        self.wfile.write(body)


    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        content_length = int(self.headers.get('Content-Length', 0))
        body = json.loads(self.rfile.read(content_length)) if content_length else {}

        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

        if path == "/trades/sync":
            save_trades(body if isinstance(body, list) else [])
            self.wfile.write(json.dumps({"ok": True, "count": len(body)}).encode())

        elif path == "/trades/add":
            trades = load_trades()
            body["id"] = int(time.time() * 1000)
            body["status"] = "OPEN"
            trades.append(body)
            save_trades(trades)
            self.wfile.write(json.dumps({"ok": True, "trade": body}).encode())

        elif path == "/trades/update":
            trade_id = body.get("id")
            updates = {k: v for k, v in body.items() if k != "id"}
            trades = load_trades()
            for t in trades:
                if t["id"] == trade_id:
                    t.update(updates)
                    break
            save_trades(trades)
            self.wfile.write(json.dumps({"ok": True}).encode())

        elif path == "/trades/close":
            trade_id = body.get("id")
            exit_price = body.get("exitPrice")
            trades = load_trades()
            for t in trades:
                if t["id"] == trade_id and t["status"] == "OPEN":
                    from datetime import datetime
                    pnl = (exit_price - t["entry"]) * t["size"] if t["dir"] == "LONG" else (t["entry"] - exit_price) * t["size"]
                    t.update({
                        "status": "CLOSED",
                        "exitPrice": exit_price,
                        "exitDate": datetime.utcnow().isoformat()[:16].replace("T", " "),
                        "pnl": round(pnl, 2),
                        "rr": round((exit_price - t["entry"]) / (t["entry"] - t["stop"]), 2) if t["dir"] == "LONG" else round((t["entry"] - exit_price) / (t["stop"] - t["entry"]), 2)
                    })
                    break
            save_trades(trades)
            self.wfile.write(json.dumps({"ok": True, "pnl": round(pnl, 2)}).encode())

        else:
            self.wfile.write(json.dumps({"error": "not found"}).encode())

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        # Query string ayrıştır
        parsed = urlparse(self.path)
        path = parsed.path
        params = parse_qs(parsed.query)

        if path == "/health":
            self.send_json(200, {"ok": True, "port": PORT})

        elif path == "/data":
            d = get_data()
            if d:
                self.send_json(200, d)
            else:
                self.send_json(503, {"error": "Deribit fetch failed"})

        elif path == "/refresh":
            with cache["lock"]:
                cache["ts"] = 0
            d = get_data()
            if d:
                self.send_json(200, d)
            else:
                self.send_json(503, {"error": "refresh failed"})

        elif path == "/trades":
            self.send_json(200, load_trades())

        elif path == "/history":
            self.send_json(200, read_state_log(200))

        elif path == "/attribution":
            rows = read_state_log(500)
            scalars = [float(r.get("scalar",1)) for r in rows if r.get("scalar")]
            report = {"rows":len(rows),"avg_scalar":round(sum(scalars)/len(scalars),4) if scalars else None}
            self.send_json(200, report)

        elif path == "/llm-filter":
            # /llm-filter?gamma_score=0.42&regime=LONG_GAMMA
            try:
                gamma_score = float(params.get("gamma_score", [0])[0])
                regime = params.get("regime", ["NEUTRAL"])[0]
            except:
                self.send_json(400, {"error": "gamma_score ve regime parametreleri gerekli"})
                return

            if False:  # Ollama kullanıyor
                self.send_json(503, {"error": "Ollama çalışmıyor, ollama serve başlat", "verdict": "NÖTR", "confidence": 0})
                return

            # LLM filter'ı arka planda çalıştır (blocking ama timeout'lu)
            try:
                result = run_llm_filter(gamma_score, regime)
                self.send_json(200, result)
            except Exception as e:
                self.send_json(500, {"error": str(e), "verdict": "NÖTR", "confidence": 0})

        else:
            self.send_json(404, {"error": "not found"})

# ── Main ───────────────────────────────────────────────────────────

# ── GitHub Actions Cron Modu ──────────────────────────────────────
import sys as _sys

def run_cron():
    """GitHub Actions'tan her 5 dakikada çalışır."""
    import json, os
    
    SUPABASE_URL = os.environ.get("SUPABASE_URL","")
    SUPABASE_KEY = os.environ.get("SUPABASE_KEY","")
    
    if not SUPABASE_URL or not SUPABASE_KEY:
        print("[CRON] Supabase credentials eksik")
        return
    
    print("[CRON] Veri çekiliyor...")
    data = build_data()
    if not data:
        print("[CRON] Veri alınamadı")
        return
    
    print(f"[CRON] Spot: {data.get('spot')}, Regime: {data.get('regime')}")
    
    # Market snapshot kaydet
    headers = {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json"
    }
    
    import urllib.request, json as _json
    snapshot = {
        "spot": data.get("spot"),
        "regime": data.get("regime"),
        "gamma_regime": data.get("gamma_regime"),
        "total_net_gex": data.get("total_net_gex"),
        "hvl": data.get("hvl"),
        "flip_point": data.get("flip_point"),
        "max_pain": data.get("max_pain"),
        "iv_rank": data.get("iv_rank"),
        "term_shape": data.get("term_shape"),
        "long_ok": data.get("long_ok"),
        "short_ok": data.get("short_ok"),
        "front_iv": data.get("front_iv"),
        "hv_30d": data.get("hv_30d"),
        "pc_ratio": data.get("pc_ratio"),
        "call_resistance": data.get("call_resistance"),
        "put_support": data.get("put_support"),
        "call_resistance_0dte": data.get("call_resistance_0dte"),
        "put_support_0dte": data.get("put_support_0dte"),
        "option_score": data.get("option_score"),
        "vol_score": data.get("vol_score"),
        "momentum_score": data.get("momentum_score"),
        "n_contracts": data.get("n_contracts"),
        "expiry": data.get("expiry"),
        "gamma_analysis": data.get("gamma_analysis"),
        "menthorq": data.get("menthorq"),
        "funding": data.get("funding"),
        "layer_budget": data.get("layer_budget"),
        "pos_gex_nodes": data.get("pos_gex_nodes"),
        "neg_gex_nodes": data.get("neg_gex_nodes"),
        "call_walls": data.get("call_walls"),
        "put_walls": data.get("put_walls"),
        "term_ivs": data.get("term_ivs"),
        "hv_30d": data.get("hv_30d"),
        "funding_rate": data.get("funding_rate"),
        "oi_data": data.get("oi_data"),
        "surface_data": data.get("surface_data"),
        "taker_flow": data.get("taker_flow"),  # 6 Ara: snapshots.taker_flow JSONB (önceden DB'ye hiç yazılmıyordu)
        "vanna_charm": data.get("vanna_charm"),
        "flip_zone": data.get("flip_zone"),
        # ─── Karar Piramidi backend hesabı (Yaklaşım A) ───
        **(lambda _p: {
            "pyramid_total":    _p.get("total_score") if _p else None,
            "pyramid_decision": _p.get("decision") if _p else None,
            "pyramid_blocked":  _p.get("blocked") if _p else None,
            "pyramid_layers":   _p.get("layers") if _p else None,
        })(_compute_pyramid_state(data)),
        "timestamp": __import__("datetime").datetime.utcnow().isoformat()
    }
    
    try:
        req = urllib.request.Request(
            f"{SUPABASE_URL}/rest/v1/snapshots",
            data=_json.dumps(snapshot).encode(),
            headers=headers,
            method="POST"
        )
        urllib.request.urlopen(req)
        print("[CRON] Snapshot kaydedildi")
    except Exception as e:
        print(f"[CRON] Snapshot hatasi: {e}")
    
    # Günlük otomatik opsiyon notu (sadece sabah 06:00-07:00 UTC arası)
    import datetime as _dt_note
    now_h = _dt_note.datetime.utcnow().hour
    today_str = _dt_note.datetime.utcnow().strftime("%Y-%m-%d")
    
    spot = data.get("spot",0)
    regime = data.get("regime","")
    gamma = data.get("gamma_regime","")
    gex = data.get("total_net_gex",0)
    hvl = data.get("hvl",0)
    iv_rank = data.get("iv_rank",0)
    term = data.get("term_shape","")
    ga = data.get("gamma_analysis",{}) or {}
    flip_dist = ga.get("flip_distance_pct",0) or 0
    max_pain = data.get("max_pain",0) or 0
    expiry = data.get("expiry",{}) or {}
    
    # Her zaman çalıştır — ama aynı günde bir kez kaydet
    try:
        # Bugün zaten not var mı?
        check_req = urllib.request.Request(
            f"{SUPABASE_URL}/rest/v1/option_notes?date=gte.{today_str}%2000:00&limit=1",
            headers={
                "apikey": SUPABASE_KEY,
                "Authorization": f"Bearer {SUPABASE_KEY}",
                "Content-Type": "application/json"
            }, method="GET"
        )
        with urllib.request.urlopen(check_req) as r:
            existing = _json.loads(r.read())
        
        if not existing:
            # Otomatik not üret
            bull = regime in ("IDEAL_LONG","BULLISH_HIGH_VOL") and spot>hvl and gex>0
            bear = regime in ("BEARISH_VOLATILE","BEARISH_LOW_VOL") and spot<hvl and gex<0
            flip_near = flip_dist < 2.0
            
            if bull and not flip_near:
                note_text = f"AUTO: {regime.replace('_',' ')} · GEX +{gex/1000:.0f}K · Spot ${spot:.0f} HVL ${hvl:.0f} üstünde · {term} · IV Rank {iv_rank:.0f}% · Max Pain ${max_pain:.0f} · LONG bias"
            elif bear:
                note_text = f"AUTO: {regime.replace('_',' ')} · GEX {gex/1000:.0f}K · Spot ${spot:.0f} HVL ${hvl:.0f} altında · {term} · IV Rank {iv_rank:.0f}% · SHORT bias"
            elif flip_near:
                note_text = f"AUTO: Flip bölgesi · Spot ${spot:.0f} HVL ${hvl:.0f} · Mesafe {flip_dist:.1f}% · {regime.replace('_',' ')} · Yön belirsiz, bekleme"
            else:
                note_text = f"AUTO: {regime.replace('_',' ')} · GEX {gex/1000:.0f}K · IV Rank {iv_rank:.0f}% · {term} · Nötr"
            
            note_data = {
                "text": note_text,
                "date": _dt_note.datetime.utcnow().strftime("%Y-%m-%d %H:%M"),
                "spot": spot,
                "regime": regime
            }
            note_req = urllib.request.Request(
                f"{SUPABASE_URL}/rest/v1/option_notes",
                data=_json.dumps(note_data).encode(),
                headers={
                    "apikey": SUPABASE_KEY,
                    "Authorization": f"Bearer {SUPABASE_KEY}",
                    "Content-Type": "application/json",
                    "Prefer": "return=minimal"
                },
                method="POST"
            )
            urllib.request.urlopen(note_req)
            print(f"[CRON] Otomatik opsiyon notu kaydedildi: {note_text[:60]}...")
        else:
            print("[CRON] Bugün zaten opsiyon notu var")
    except Exception as e:
        print(f"[CRON] Opsiyon notu hatasi: {e}")
    
    # ── Taleb Shadow Logger ──────────────────────────────────────
    taleb = data.get("taleb")
    if taleb:
        try:
            import datetime as _dt_taleb
            shadow_gex = taleb.get("shadow_gex", {})
            rehedge = taleb.get("rehedge_band", {})
            pin = taleb.get("pin_risk", {})
            
            # Sinyal hesapla -- yonlu: dogrulanmis GEX islareti + risk filtresi
            # v1 (eski): risk/guvenlik sinyaliydi (yonsuz, her zaman 1 donuyordu)
            # v2 (hatali): shadow_gex.regime kullanildi -- bu TUM zincirdeki
            #   call/put OI dengesizligini olcuyor, anlik fiyat yonunu degil.
            #   BTC'de OTM call OI yapisal olarak put'tan fazla olma egiliminde
            #   (kaldiracli yukselis bahisleri ucuz), bu yuzden SHADOW_POSITIVE
            #   neredeyse hep cikiyordu -- canli veride dogrulandi (15/15 satir=1).
            # v3 (duzeltme): total_net_gex'in isareti kullaniliyor -- bu deger
            #   spot-yakin strike'lara odakli, regime etiketini (BULLISH/BEARISH_*)
            #   zaten besleyen, sistemin geri kalaninin guvendigi metrik.
            pin_score = pin.get("pin_score", 0) or 0
            amplifier = shadow_gex.get("gex_amplifier", 1) or 1
            band_pct = rehedge.get("band_pct", 0) or 0
            net_gex_now = data.get("total_net_gex") or 0
            shadow_direction = 1 if net_gex_now > 0 else -1

            if pin_score >= 7.5:
                # Pin riski cok yuksek -> yon tahmin etme, signal sifirla
                taleb_signal = 0
            elif amplifier > 1.3:
                # Yuksek amplifier: Shadow GEX mevcut yonun tersine surpriz yaratabilir
                taleb_signal = shadow_direction * -1
            else:
                taleb_signal = shadow_direction
            
            log_entry = {
                "timestamp": _dt_taleb.datetime.utcnow().isoformat(),
                "spot": data.get("spot"),
                "taleb_signal": taleb_signal,
                "pin_score": round(pin_score, 3),
                "amplifier": round(amplifier, 3),
                "band_pct": round(band_pct, 3),
                "vol_regime": taleb.get("vol_regime", "normal"),
                "regime": data.get("regime", ""),
            }
            
            log_req = urllib.request.Request(
                f"{SUPABASE_URL}/rest/v1/taleb_shadow_log",
                data=_json.dumps(log_entry).encode(),
                headers={
                    "apikey": SUPABASE_KEY,
                    "Authorization": f"Bearer {SUPABASE_KEY}",
                    "Content-Type": "application/json",
                    "Prefer": "return=minimal"
                },
                method="POST"
            )
            urllib.request.urlopen(log_req)
            print(f"[TALEB] Shadow log kaydedildi: signal={taleb_signal} pin={pin_score:.1f} amp={amplifier:.2f}")
            # -- Regime Logger DEVRE DISI (15 Tem 2026) --
            # NEDEN KAPATILDI (korlemesine geri acma, once bu notu oku):
            #  1) compute_hurst SEVIYE serisine R/S uyguluyordu (getiriye degil) + lags=[2,4,...]
            #     dejenere kucuk lag iceriyordu -> H mekanik olarak ~0.9 cikiyordu.
            #     KANIT: sentetik SAF RASSAL yuruyuse bile H=0.877 "TRENDING" dedi.
            #     regime_log tablosunda biriken tum satirlar bu yuzden COP.
            #  2) EP Chan esikleri (0.45/0.55) bu tahmin edici icin gecersiz: R/S kucuk
            #     orneklemde yukari bias'li, rassal yuruyus bile n=100'de H~0.62 veriyor.
            #  3) DUZELTILSE BILE SINYAL YOK: getiri serisi + min_lag=8 ile olculdu,
            #     ayni uzunlukta 200 rassal yuruyus null dagilimina karsi sinandi:
            #       n=100: BTC H=0.678 vs null mean=0.621 sd=0.092 -> z=0.63 (%74 persentil)
            #       n=500: BTC H=0.593 vs null mean=0.572 sd=0.041 -> z=0.50 (%68 persentil)
            #     Iki pencerede de |z|<1.65 -> BTC 4H getirileri rassal yuruyusten
            #     AYIRT EDILEMIYOR. ADF de bagimsiz olarak ayni sonuc (p=0.157>0.05).
            #  GERI ACMA KOSULU: sadece (a) getiri serisi, (b) min_lag>=8, (c) esikler
            #  olculmus null dagilimdan kalibre (n=500 icin 0.504/0.640), (d) BTC null'a
            #  karsi |z|>1.65 cikarsa. Bu kosullar saglanmadan sleeve_gate'e ASLA baglanma.
            #  Dosya (regime_logger.py) duruyor, sadece cagri kapali.
            # -- Gamma Fatigue (observe-only, henuz trade mantigina girmiyor) --
            try:
                from gamma_fatigue_integration import run_gamma_fatigue_tick
                run_gamma_fatigue_tick(data, pin, shadow_gex, rehedge)
            except Exception as e:
                print(f"[GAMMA_FATIGUE] hata: {e}")
            
            # 1 saat onceki kayitlari guncelle (direction check)
            one_hour_ago = (_dt_taleb.datetime.utcnow() - _dt_taleb.timedelta(hours=1)).isoformat()
            check_url = f"{SUPABASE_URL}/rest/v1/taleb_shadow_log?timestamp=lte.{one_hour_ago[:19]}&spot_1h_later=is.null&order=timestamp.asc&limit=5"
            check_req2 = urllib.request.Request(
                check_url,
                headers={
                    "apikey": SUPABASE_KEY,
                    "Authorization": f"Bearer {SUPABASE_KEY}"
                },
                method="GET"
            )
            with urllib.request.urlopen(check_req2) as r:
                old_logs = _json.loads(r.read())
            
            current_spot = data.get("spot", 0)
            for old_log in old_logs:
                old_spot = old_log.get("spot", 0)
                old_signal = old_log.get("taleb_signal", 0)
                if not old_spot: continue
                pct_move = (current_spot - old_spot) / old_spot * 100
                correct = (old_signal == 1 and pct_move > 0) or (old_signal == -1 and pct_move < 0)
                update_data = {
                    "spot_1h_later": current_spot,
                    "pct_move": round(pct_move, 3),
                    "direction_correct": correct if old_signal != 0 else None,
                    "accuracy_note": f"signal={old_signal} move={pct_move:+.2f}% {'DOGRU' if correct else 'YANLIS' if old_signal != 0 else 'NOTR'}"
                }
                update_req = urllib.request.Request(
                    f"{SUPABASE_URL}/rest/v1/taleb_shadow_log?id=eq.{old_log['id']}",
                    data=_json.dumps(update_data).encode(),
                    headers={
                        "apikey": SUPABASE_KEY,
                        "Authorization": f"Bearer {SUPABASE_KEY}",
                        "Content-Type": "application/json",
                        "Prefer": "return=minimal"
                    },
                    method="PATCH"
                )
                urllib.request.urlopen(update_req)
            
            if old_logs:
                correct_count = sum(1 for l in old_logs if l.get("direction_correct") == True)
                print(f"[TALEB] {len(old_logs)} eski kayit guncellendi, {correct_count} dogru")
                
        except Exception as e:
            print(f"[TALEB] Shadow log hatasi: {e}")

    print("[CRON] Tamamlandi")


if __name__ == "__main__" and len(_sys.argv) > 1 and _sys.argv[1] == "--cron":
    run_cron()
elif __name__ == "__main__":
    import http.server, socketserver
    PORT = int(os.environ.get("PORT", 7432))
    print(f"[INFO] Server basliyor port {PORT}")
    with socketserver.TCPServer(("", PORT), Handler) as httpd:
        httpd.serve_forever()
