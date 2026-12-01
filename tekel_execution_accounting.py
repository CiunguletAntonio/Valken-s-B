#!/usr/bin/env python3
"""Exact execution accounting helpers for TEKEL.

The module is deliberately pure: it parses Binance FULL order responses or
hydrated ``fills`` rows, computes net base quantity after commissions, and
builds realized PnL without silently treating estimates as exact values.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

ZERO = Decimal("0")


def dec(value: Any, default: Decimal = ZERO) -> Decimal:
    try:
        if value is None or value == "":
            return default
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return default


@dataclass(frozen=True)
class CommissionComponent:
    asset: str
    amount: Decimal
    usdc_value: Decimal
    valuation_source: str
    embedded_in_cashflow: bool

    def to_dict(self) -> Dict[str, Any]:
        row = asdict(self)
        return {k: str(v) if isinstance(v, Decimal) else v for k, v in row.items()}


@dataclass(frozen=True)
class OrderAccounting:
    side: str
    base_asset: str
    quote_asset: str
    gross_base_qty: Decimal
    quote_qty: Decimal
    avg_price: Decimal
    base_commission_qty: Decimal
    quote_commission_qty: Decimal
    third_asset_commission_usdc: Decimal
    total_commission_usdc: Decimal
    net_base_qty: Decimal
    fill_count: int
    data_quality: str
    commissions: Tuple[CommissionComponent, ...]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "side": self.side,
            "base_asset": self.base_asset,
            "quote_asset": self.quote_asset,
            "gross_base_qty": str(self.gross_base_qty),
            "quote_qty": str(self.quote_qty),
            "avg_price": str(self.avg_price),
            "base_commission_qty": str(self.base_commission_qty),
            "quote_commission_qty": str(self.quote_commission_qty),
            "third_asset_commission_usdc": str(self.third_asset_commission_usdc),
            "total_commission_usdc": str(self.total_commission_usdc),
            "net_base_qty": str(self.net_base_qty),
            "fill_count": self.fill_count,
            "data_quality": self.data_quality,
            "commissions": [row.to_dict() for row in self.commissions],
        }


PriceResolver = Callable[..., Tuple[Decimal, str]]


def _normalize_fills(order: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    fills = order.get("fills")
    if not isinstance(fills, list):
        return []
    return [row for row in fills if isinstance(row, Mapping)]


def fills_complete_for_accounting(order: Mapping[str, Any]) -> bool:
    """Return True only when every fill has usable economics and commission data.

    Binance ``FULL``/``myTrades`` rows carry quantity, price (or quote quantity),
    commission and commission asset.  Synthetic cumulative rows occasionally
    preserve quantity while losing quote/price or commission provenance.  Such a
    mixture must never be promoted to exact accounting merely because *some*
    fills are complete.
    """
    fills = _normalize_fills(order)
    if not fills:
        return False
    for row in fills:
        qty = dec(row.get("qty"))
        price = dec(row.get("price"))
        quote = dec(row.get("quoteQty"))
        if qty <= 0 or (quote <= 0 and price <= 0):
            return False
        if "commission" not in row and "commission_amount" not in row:
            return False
        asset = str(row.get("commissionAsset") or row.get("commission_asset") or "").strip()
        if not asset:
            return False
    return True


def summarize_order(
    order: Mapping[str, Any],
    *,
    side: str,
    base_asset: str,
    quote_asset: str = "USDC",
    price_resolver: Optional[PriceResolver] = None,
) -> OrderAccounting:
    """Build exact accounting from Binance fills when available.

    ``price_resolver`` returns ``(USDC price, source_label)`` for third-party fee
    assets such as BNB. Base-asset fees are valued at the fill average and quote
    fees are already denominated in USDC.
    """
    side_u = str(side or order.get("side") or "").upper()
    base_u = str(base_asset).upper()
    quote_u = str(quote_asset).upper()
    gross_qty = dec(order.get("executedQty"))
    quote_qty = dec(order.get("cummulativeQuoteQty", order.get("cumulativeQuoteQty")))
    avg_price = quote_qty / gross_qty if gross_qty > 0 else ZERO
    fills = _normalize_fills(order)

    # FULL order responses can have better per-fill quantities than top-level
    # fields, especially when a synthetic combined exit was assembled locally.
    fill_gross = sum((dec(row.get("qty")) for row in fills), ZERO)
    fill_quotes: List[Decimal] = []
    fill_economics_complete = bool(fills)
    for row in fills:
        qty = dec(row.get("qty"))
        price = dec(row.get("price"))
        quote = dec(row.get("quoteQty"))
        if quote <= 0 and qty > 0 and price > 0:
            quote = qty * price
        if qty <= 0 or quote <= 0:
            fill_economics_complete = False
        fill_quotes.append(max(ZERO, quote))
    fill_quote = sum(fill_quotes, ZERO)
    if fill_gross > 0:
        gross_qty = fill_gross
    if fill_quote > 0:
        quote_qty = fill_quote
    if gross_qty > 0 and quote_qty > 0:
        avg_price = quote_qty / gross_qty

    components: List[CommissionComponent] = []
    base_fee = ZERO
    quote_fee = ZERO
    third_fee_usdc = ZERO
    total_fee_usdc = ZERO
    exact_commission_rows = 0
    third_asset_fee_seen = False
    third_asset_unvalued = False
    third_asset_estimated = False
    order_ts_ms = dec(order.get("transactTime", order.get("updateTime", order.get("time", 0))))

    for row in fills:
        asset = str(row.get("commissionAsset") or row.get("commission_asset") or "").upper()
        amount = dec(row.get("commission", row.get("commission_amount")))
        if not asset:
            continue
        exact_commission_rows += 1
        if amount <= 0:
            continue
        fill_price = dec(row.get("price"), avg_price)
        fill_ts_ms = dec(row.get("time", row.get("transactTime", order_ts_ms)), order_ts_ms)
        if asset == quote_u:
            quote_fee += amount
            value = amount
            source = "quote_asset_exact"
            embedded = False
        elif asset == base_u:
            base_fee += amount
            value = amount * (fill_price if fill_price > 0 else avg_price)
            source = "base_asset_at_fill_price"
            embedded = side_u == "BUY"
        else:
            third_asset_fee_seen = True
            price = ZERO
            source = "third_asset_unvalued"
            if price_resolver is not None:
                try:
                    try:
                        price, source = price_resolver(asset, int(fill_ts_ms))
                    except TypeError:
                        price, source = price_resolver(asset)
                except Exception:
                    price, source = ZERO, "third_asset_price_resolution_failed"
            value = amount * max(ZERO, price)
            third_fee_usdc += value
            embedded = False
            source_l = str(source).lower()
            if value <= 0:
                third_asset_unvalued = True
            elif "exact" not in source_l:
                third_asset_estimated = True
        total_fee_usdc += value
        components.append(CommissionComponent(asset, amount, value, source, embedded))

    if fills and not fill_economics_complete:
        quality = "INCOMPLETE_FILLS"
    elif fills and exact_commission_rows == len(fills):
        if third_asset_unvalued:
            quality = "EXACT_FILLS_UNVALUED_THIRD_ASSET_FEE"
        elif third_asset_fee_seen and third_asset_estimated:
            quality = "EXACT_FILLS_ESTIMATED_THIRD_ASSET_FEE"
        else:
            quality = "EXACT_FILLS"
    elif fills:
        quality = "PARTIAL_FILLS"
    else:
        quality = "MISSING_FILLS"

    net_base_qty = gross_qty
    if side_u == "BUY":
        net_base_qty = max(ZERO, gross_qty - base_fee)

    return OrderAccounting(
        side=side_u,
        base_asset=base_u,
        quote_asset=quote_u,
        gross_base_qty=gross_qty,
        quote_qty=quote_qty,
        avg_price=avg_price,
        base_commission_qty=base_fee,
        quote_commission_qty=quote_fee,
        third_asset_commission_usdc=third_fee_usdc,
        total_commission_usdc=total_fee_usdc,
        net_base_qty=net_base_qty,
        fill_count=len(fills),
        data_quality=quality,
        commissions=tuple(components),
    )


def realized_trade_accounting(
    *,
    buy: OrderAccounting,
    sell: OrderAccounting,
    sold_qty: Optional[Decimal] = None,
) -> Dict[str, Any]:
    """Compute realized price PnL and fee-aware net PnL.

    Gross price PnL is evaluated on the actually sold quantity. BUY base-asset
    commission is then deducted as an explicit fee, so it is not hidden in the
    smaller sell quantity. Residual inventory is reported and not silently
    treated as realized.
    """
    qty = max(ZERO, sold_qty if sold_qty is not None else sell.gross_base_qty)
    buy_avg = buy.avg_price
    sell_proceeds = sell.quote_qty
    # A SELL commission charged in the base asset consumes inventory in
    # addition to ``executedQty``.  Binance normally charges SELL fees in the
    # quote asset (or BNB), but the accounting contract must remain correct for
    # every supported commission asset and for mocked/replayed executions.
    sell_base_fee_qty = max(ZERO, sell.base_commission_qty)
    inventory_consumed_qty = qty + sell_base_fee_qty
    residual_qty = max(ZERO, buy.net_base_qty - inventory_consumed_qty)

    # Reconstruct the no-fee economic sale for SELL commissions charged in the
    # base asset.  The commission quantity was purchased and then consumed by
    # Binance, so it belongs in both the gross price path and the explicit fee.
    sell_base_fee_usdc = sell_base_fee_qty * sell.avg_price
    hypothetical_gross_proceeds = sell_proceeds + sell_base_fee_usdc
    gross_price_pnl = hypothetical_gross_proceeds - (inventory_consumed_qty * buy_avg)

    buy_base_fee_usdc = buy.base_commission_qty * buy_avg
    # Allocate BUY fees to the realized fraction.  Final trade closure normally
    # realizes 100%, while this prevents a partial fill from recognizing all
    # historical entry fees prematurely.
    if buy.net_base_qty > 0:
        realized_fraction = min(Decimal("1"), inventory_consumed_qty / buy.net_base_qty)
    else:
        realized_fraction = Decimal("1")
    allocated_buy_fees = buy.total_commission_usdc * realized_fraction
    realized_fees = allocated_buy_fees + sell.total_commission_usdc
    net_pnl = gross_price_pnl - realized_fees
    cost_basis = (inventory_consumed_qty * buy_avg) + allocated_buy_fees
    gross_pct = gross_price_pnl / cost_basis if cost_basis > 0 else ZERO
    net_pct = net_pnl / cost_basis if cost_basis > 0 else ZERO

    qualities = {buy.data_quality, sell.data_quality}
    if any("INCOMPLETE" in value for value in qualities):
        quality = "QUARANTINED_INCOMPLETE_FILLS"
    elif any("UNVALUED" in value for value in qualities):
        quality = "DEGRADED_UNVALUED_COMMISSION"
    elif qualities == {"EXACT_FILLS"}:
        quality = "EXACT_FILLS"
    elif any("ESTIMATED_THIRD_ASSET_FEE" in value for value in qualities):
        quality = "EXACT_FILLS_ESTIMATED_THIRD_ASSET_FEE"
    elif "MISSING_FILLS" in qualities:
        quality = "DEGRADED_MISSING_FILLS"
    else:
        quality = "PARTIAL_FILLS"

    return {
        "gross_price_pnl_usdc": str(gross_price_pnl),
        "gross_pnl_pct": float(gross_pct),
        "realized_fees_usdc": str(realized_fees),
        "allocated_buy_fees_usdc": str(allocated_buy_fees),
        "buy_base_fee_usdc": str(buy_base_fee_usdc),
        "sell_base_fee_usdc": str(sell_base_fee_usdc),
        "realized_cost_basis_usdc": str(cost_basis),
        "realized_net_pnl_usdc": str(net_pnl),
        "realized_net_pnl_pct": float(net_pct),
        "pnl_data_quality": quality,
        "sold_qty": str(qty),
        "sell_base_fee_qty": str(sell_base_fee_qty),
        "inventory_consumed_qty": str(inventory_consumed_qty),
        "residual_base_qty": str(residual_qty),
        "buy_accounting": buy.to_dict(),
        "sell_accounting": sell.to_dict(),
    }
