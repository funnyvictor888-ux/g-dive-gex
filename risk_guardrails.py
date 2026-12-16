#!/usr/bin/env python3
"""
risk_guardrails.py — Deribit executor onunde 4-katman safety net.
Entegre: deribit_executor.place_*() cagrisindan once check_all().
Live-ready: parametreler oran bazli (olcek-bagimsiz).
Esikler 56-trade historical paper tarama ile dogrulandi (16 Ara 2026).
"""
from dataclasses import dataclass
from typing import Tuple, List
import logging

logger = logging.getLogger(__name__)


@dataclass
class GuardrailConfig:
    daily_loss_pct: float = 0.05        # Intraday realize PnL <= -%5 eq -> yeni giris dur
    max_concurrent: int = 1             # 1 parent position (PYRAMID sirali, FRAC exempt)
    max_notional_ratio: float = 2.0     # notional <= eq * 2.0 (2x lev tasarim)
    min_contract_qty: int = 1           # BTC-PERP min 1 contract = $10 notional
    deribit_contract_usd: float = 10.0  # Info


DEFAULT_CONFIG = GuardrailConfig()


@dataclass
class OrderContext:
    equity: float                       # Deribit get_account_summary.equity
    intraday_realized_pnl: float        # NY 00:00 UTC'den beri kapali trade PnL toplami
    open_parent_positions: int          # Parent only (FRAC partial exempt)
    proposed_contracts: int             # Bu order icin contract sayisi
    proposed_notional_usd: float        # contracts * $10


def check_daily_loss(ctx, cfg=DEFAULT_CONFIG):
    if ctx.equity <= 0:
        return False, "ZERO_EQUITY: eq={:.2f}".format(ctx.equity)
    threshold = -ctx.equity * cfg.daily_loss_pct
    if ctx.intraday_realized_pnl <= threshold:
        pct = ctx.intraday_realized_pnl / ctx.equity * 100
        return False, "DAILY_LOSS: intraday PnL ${:.2f} ({:+.1f}%) <= -{:.0f}% esigi (${:.2f})".format(
            ctx.intraday_realized_pnl, pct, cfg.daily_loss_pct * 100, threshold)
    return True, ""


def check_max_concurrent(ctx, cfg=DEFAULT_CONFIG):
    if ctx.open_parent_positions >= cfg.max_concurrent:
        return False, "MAX_CONCURRENT: {} parent >= {} limit".format(
            ctx.open_parent_positions, cfg.max_concurrent)
    return True, ""


def check_position_size(ctx, cfg=DEFAULT_CONFIG):
    if ctx.equity <= 0:
        return False, "ZERO_EQUITY: eq={:.2f}".format(ctx.equity)
    ratio = ctx.proposed_notional_usd / ctx.equity
    if ratio > cfg.max_notional_ratio:
        return False, "NOTIONAL_RATIO: ${:.0f}/${:.0f} = {:.2f}x > {:.1f}x cap".format(
            ctx.proposed_notional_usd, ctx.equity, ratio, cfg.max_notional_ratio)
    return True, ""


def check_min_contract(ctx, cfg=DEFAULT_CONFIG):
    if ctx.proposed_contracts < cfg.min_contract_qty:
        return False, "MIN_CONTRACT: {} < {} (sermaye yetersiz veya stop cok dar)".format(
            ctx.proposed_contracts, cfg.min_contract_qty)
    return True, ""


def check_all(ctx, cfg=DEFAULT_CONFIG):
    """Tum kontroller. Returns (allowed: bool, reasons: List[str])."""
    reasons = []
    for check in [check_daily_loss, check_max_concurrent, check_position_size, check_min_contract]:
        ok, reason = check(ctx, cfg)
        if not ok:
            reasons.append(reason)
    return len(reasons) == 0, reasons


# ========================
# CLI smoke test
# ========================
if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2 or sys.argv[1] != "test":
        print("Kullanim: python risk_guardrails.py test")
        sys.exit(1)

    print("=== risk_guardrails smoke test ===\n")

    # 1: Normal
    ctx = OrderContext(equity=500, intraday_realized_pnl=-10, open_parent_positions=0,
                       proposed_contracts=33, proposed_notional_usd=330)
    allowed, reasons = check_all(ctx)
    print("S1 normal:          allowed={} reasons={}".format(allowed, reasons))
    assert allowed

    # 2: Daily loss
    ctx = OrderContext(equity=500, intraday_realized_pnl=-30, open_parent_positions=0,
                       proposed_contracts=33, proposed_notional_usd=330)
    allowed, reasons = check_all(ctx)
    print("S2 daily_loss:      allowed={} reasons={}".format(allowed, reasons))
    assert not allowed and "DAILY_LOSS" in reasons[0]

    # 3: Concurrent
    ctx = OrderContext(equity=500, intraday_realized_pnl=0, open_parent_positions=1,
                       proposed_contracts=33, proposed_notional_usd=330)
    allowed, reasons = check_all(ctx)
    print("S3 concurrent:      allowed={} reasons={}".format(allowed, reasons))
    assert not allowed and "MAX_CONCURRENT" in reasons[0]

    # 4: Notional
    ctx = OrderContext(equity=500, intraday_realized_pnl=0, open_parent_positions=0,
                       proposed_contracts=200, proposed_notional_usd=2000)
    allowed, reasons = check_all(ctx)
    print("S4 notional:        allowed={} reasons={}".format(allowed, reasons))
    assert not allowed and "NOTIONAL_RATIO" in reasons[0]

    # 5: Min contract
    ctx = OrderContext(equity=500, intraday_realized_pnl=0, open_parent_positions=0,
                       proposed_contracts=0, proposed_notional_usd=0)
    allowed, reasons = check_all(ctx)
    print("S5 min_contract:    allowed={} reasons={}".format(allowed, reasons))
    assert not allowed and "MIN_CONTRACT" in reasons[0]

    # 6: Multi-fail (3 fail: daily + concurrent + min; notional=0 passes)
    ctx = OrderContext(equity=500, intraday_realized_pnl=-30, open_parent_positions=1,
                       proposed_contracts=0, proposed_notional_usd=0)
    allowed, reasons = check_all(ctx)
    print("S6 multi-fail:      allowed={} n_reasons={}".format(allowed, len(reasons)))
    assert not allowed and len(reasons) == 3

    # 7: Zero equity
    ctx = OrderContext(equity=0, intraday_realized_pnl=0, open_parent_positions=0,
                       proposed_contracts=1, proposed_notional_usd=10)
    allowed, reasons = check_all(ctx)
    print("S7 zero_equity:     allowed={} reasons={}".format(allowed, reasons))
    assert not allowed and "ZERO_EQUITY" in reasons[0]

    # 8: Daily loss tam esikte
    ctx = OrderContext(equity=1000, intraday_realized_pnl=-50, open_parent_positions=0,
                       proposed_contracts=50, proposed_notional_usd=500)
    allowed, reasons = check_all(ctx)
    print("S8 edge -5% tam:    allowed={} reasons={}".format(allowed, reasons))
    assert not allowed and "DAILY_LOSS" in reasons[0]

    print("\n=== TUM 8 SMOKE TEST GECTI ===")
