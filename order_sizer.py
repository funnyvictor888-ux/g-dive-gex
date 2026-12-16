#!/usr/bin/env python3
"""
order_sizer.py — paper trade -> borsa emir miktari (TEK DONUSUM NOKTASI)

KURAL (16 Ara, #54 ile dogrulandi):
  paper `size` = risk / (stop_mesafe x lev)  ->  ekonomik pozisyon = size x lev
  #54: 0.0709 x 1409 x 2 = $200 = planlanan risk (EC:0.50)
  Borsadaki kaldirac ayari SADECE teminati belirler. Emir miktari = size x lev.

Desteklenen enstrumanlar (hepsi BTC cinsinden miktar, dogrusal USD PnL — paper ile ayni):
  binance  BTCUSDT               adim 0.001 BTC
  deribit  BTC_USDC-PERPETUAL    adim 0.0001 BTC
INVERSE (BTC-PERPETUAL, miktar USD, PnL BTC) REDDEDILIR.

Son kontrol: borsa_miktari x |entry - stop| planlanan riskin +-TOL icinde degilse EMIR YOK.
Bu tek kontrol hem yarim-pozisyon hatasini hem USD/BTC birim hatasini yakalar.

Test: python3 order_sizer.py   (birim testleri calistirir)
"""
from decimal import Decimal, ROUND_DOWN

VENUES = {
    # step/min_qty/min_notional: varsayilan; canlida exchangeInfo / get_instruments ile override et
    "binance": {"instrument": "BTCUSDT", "step": Decimal("0.001"), "min_qty": Decimal("0.001"),
                "min_notional": Decimal("50"), "tick": Decimal("0.1")},  # 16 Ara exchangeInfo: minNotional 50,
    "deribit": {"instrument": "BTC_USDC-PERPETUAL", "step": Decimal("0.0001"), "min_qty": Decimal("0.0001"),
                "min_notional": Decimal("0"), "tick": Decimal("0.1")},  # 16 Ara testnet get_instrument: tick 0.1,
}
INVERSE = {"BTC-PERPETUAL"}
RISK_TOL = 0.05          # ust sinir: plan riskini en fazla %5 ASABILIR
RISK_TOL_UNDER = 0.25    # alt sinir: adim yuvarlamasi (floor) kucuk sermayede riski %25e kadar AZALTABILIR (guvenli yon)
BASE_RISK_USD = 400.0    # C4: planlanan risk = 400 x EC (ec_mult)


class SizingError(ValueError):
    pass


def floor_to(x, step):
    x = Decimal(str(x)); step = Decimal(str(step))
    return (x / step).to_integral_value(rounding=ROUND_DOWN) * step


def round_price(p, tick, exit_side):
    """Stop tetigini tick'e yuvarla, HER ZAMAN entry'ye dogru (risk plani asla asilmaz).
    SHORT'un stop'u (exit BUY, entry'nin ustunde) -> asagi; LONG'un stop'u (exit SELL, altinda) -> yukari."""
    q = Decimal(str(p)) / Decimal(str(tick))
    from decimal import ROUND_UP
    q = q.to_integral_value(rounding=ROUND_DOWN if exit_side == "BUY" else ROUND_UP)
    return q * Decimal(str(tick))


def plan_order(trade, venue, lev, filters=None, risk_tol=RISK_TOL, scale=1.0):
    """
    trade: dict  {dir: 'LONG'|'SHORT', entry, stop, size, notes(EC:x.xx)}
    venue: 'binance' | 'deribit'
    lev  : paper kaldiraci (cfg['leverage'], C4=2)
    filters: borsadan okunan {step, min_qty, min_notional, tick} (opsiyonel override)
    scale: canli sermaye / paper equity (testnet=1.0; Binance $500 -> 500/paper_equity). Miktar ve plan riski ayni oranda olceklenir.
    Donus: dict {instrument, entry_side, exit_side, qty(str), stop_trigger(str), risk_planned, risk_order, notional}
    Hata: SizingError -> EMIR GONDERME
    """
    if venue not in VENUES:
        raise SizingError(f"bilinmeyen venue: {venue}")
    f = dict(VENUES[venue]); f.update({k: Decimal(str(v)) for k, v in (filters or {}).items()})
    if f["instrument"] in INVERSE:
        raise SizingError("INVERSE enstruman yasak (miktar USD, PnL BTC — paper modeliyle uyusmaz)")

    d = str(trade.get("dir", "")).upper()
    if d not in ("LONG", "SHORT"):
        raise SizingError(f"dir gecersiz: {d}")
    entry, stop, size = float(trade["entry"]), float(trade["stop"]), float(trade["size"])
    if not (entry > 0 and stop > 0 and size > 0 and lev >= 1):
        raise SizingError(f"gecersiz girdi entry={entry} stop={stop} size={size} lev={lev}")
    if (d == "SHORT" and stop <= entry) or (d == "LONG" and stop >= entry):
        raise SizingError(f"stop yanlis tarafta: {d} entry={entry} stop={stop}")

    import re
    m = re.search(r"EC:\s*([0-9.]+)", trade.get("notes") or "")
    if not m:
        raise SizingError("notes'ta EC: yok — planlanan risk bilinmiyor, emir yok")
    if not (0 < scale <= 1.0):
        raise SizingError(f"scale {scale} (0,1] disinda")
    risk_planned = BASE_RISK_USD * float(m.group(1)) * scale

    dist = abs(entry - stop)
    qty = floor_to(size * lev * scale, f["step"])             # <-- ANA KURAL
    if qty < f["min_qty"]:
        raise SizingError(f"qty {qty} < min {f['min_qty']}")
    notional = qty * Decimal(str(entry))
    if notional < f["min_notional"]:
        raise SizingError(f"notional {notional:.2f} < min {f['min_notional']}")

    risk_order = float(qty) * dist
    dev = risk_order / risk_planned - 1
    if dev > risk_tol or dev < -RISK_TOL_UNDER:
        raise SizingError(f"RISK UYUSMAZ: emir riski ${risk_order:.2f} vs plan ${risk_planned:.2f} "
                          f"(sapma {dev:+.1%}, qty={qty}, dist={dist:.0f}) — size/lev/birim hatasi olabilir")

    entry_side = "SELL" if d == "SHORT" else "BUY"
    exit_side = "BUY" if d == "SHORT" else "SELL"
    trig = round_price(stop, f["tick"], exit_side)
    return {"instrument": f["instrument"], "dir": d, "entry_side": entry_side, "exit_side": exit_side,
            "qty": format(qty.normalize(), "f"), "stop_trigger": format(trig.normalize(), "f"),
            "risk_planned": round(risk_planned, 2), "risk_order": round(risk_order, 2),
            "notional": float(round(notional, 2)), "risk_dev": round(dev, 4)}


# ---------------- birim testleri ----------------
def _tests():
    ok = 0
    t54 = {"dir": "SHORT", "entry": 47174.67, "stop": 48584, "size": 0.0709, "notes": "C4 ATR:940 EC:0.50"}
    for v, exp in (("binance", "0.141"), ("deribit", "0.1418")):
        p = plan_order(t54, v, 2)
        assert p["qty"] == exp, (v, p)
        assert p["entry_side"] == "SELL" and p["exit_side"] == "BUY"
        assert abs(p["risk_order"] / 200 - 1) < 0.05, p
        ok += 1
    # yarim pozisyon (lev unutuldu) -> YAKALANMALI
    try: plan_order(t54, "deribit", 1); raise AssertionError("lev=1 yakalanmadi")
    except SizingError as e: assert "RISK UYUSMAZ" in str(e); ok += 1
    # inverse yasak
    f = dict(VENUES["deribit"]); VENUES["deribit"]["instrument"] = "BTC-PERPETUAL"
    try: plan_order(t54, "deribit", 2); raise AssertionError("inverse yakalanmadi")
    except SizingError as e: assert "INVERSE" in str(e); ok += 1
    finally: VENUES["deribit"].update(f)
    # stop yanlis taraf
    try: plan_order({**t54, "stop": 46000}, "binance", 2); raise AssertionError
    except SizingError as e: assert "yanlis tarafta" in str(e); ok += 1
    # EC yok
    try: plan_order({**t54, "notes": "x"}, "binance", 2); raise AssertionError
    except SizingError as e: assert "EC" in str(e); ok += 1
    # LONG
    tl = {"dir": "LONG", "entry": 50000, "stop": 49000, "size": 0.2, "notes": "EC:1.00"}
    p = plan_order(tl, "binance", 2); assert p["qty"] == "0.4" and p["exit_side"] == "SELL" and p["risk_order"] == 400.0; ok += 1
    # min notional (binance $100)
    try: plan_order({**tl, "size": 0.0005, "stop": 49999.0, "notes": "EC:0.00125"}, "binance", 2); raise AssertionError
    except SizingError as e: assert "min" in str(e) or "RISK" in str(e); ok += 1
    # stop tick yuvarlama entry'ye dogru
    assert round_price(48584.37, "0.1", "BUY") == Decimal("48584.3")
    assert round_price(49000.04, "0.1", "SELL") == Decimal("49000.1"); ok += 1
    # float artefakti yok
    assert floor_to(0.1 + 0.2, "0.001") == Decimal("0.3"); ok += 1
    # yuvarlama kaynakli asiri kucuk pozisyon -> risk tol disi
    try: plan_order({"dir": "LONG", "entry": 50000, "stop": 30000, "size": 0.0003, "notes": "EC:0.03"}, "binance", 2); raise AssertionError
    except SizingError: ok += 1
    # scale: $500 canli / $13,400 paper -> #54 qty ~0.0053, risk ~$7.5
    p = plan_order(t54, "deribit", 2, scale=500/13400)
    assert p["qty"] == "0.0052" and abs(p["risk_order"] / (200*500/13400) - 1) < 0.05, p; ok += 1
    # scale ile Binance min notional ($50) yakalanir: 0.005 BTC x 47k = $235 OK; daha kucuk scale -> red
    try: plan_order(t54, "binance", 2, scale=0.005); raise AssertionError
    except SizingError: ok += 1
    try: plan_order(t54, "binance", 2, scale=1.5); raise AssertionError
    except SizingError as e: assert "scale" in str(e); ok += 1
    print(f"order_sizer: {ok}/{ok} test GECTI")


if __name__ == "__main__":
    _tests()
