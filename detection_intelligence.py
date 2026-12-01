"""Componente avansate pentru calitatea detecției și maturizarea alertelor.

Acest modul nu execută ordine și nu modifică sizing-ul. El interpretează dacă
un setup de reversal arată ca o pierdere reală de control a vânzătorilor sau ca
un bounce fragil. Ieșirea este o stare explicabilă, nu un scor final global.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional


def _pct(a: float, b: float) -> float:
    """Returnează variația procentuală fracționară dintre două prețuri."""
    if a <= 0:
        return 0.0
    return (b - a) / a


def _clamp(value: float, lo: float, hi: float) -> float:
    """Limitează o valoare numerică într-un interval stabil."""
    return max(lo, min(hi, value))


def _avg(values: List[float], default: float = 0.0) -> float:
    """Calculează media unei liste, cu fallback sigur."""
    return sum(values) / len(values) if values else default


def _ema(values: List[float], length: int) -> float:
    """Calculează EMA pentru o listă numerică, folosită la reclaim local."""
    if not values:
        return 0.0
    length = max(1, min(length, len(values)))
    alpha = 2.0 / (length + 1.0)
    e = values[0]
    for value in values[1:]:
        e = alpha * value + (1 - alpha) * e
    return e


def _candle_position(open_: float, high: float, low: float, close: float) -> float:
    """Măsoară unde închide lumânarea în range: 1 aproape de high, 0 aproape de low."""
    rng = high - low
    if rng <= 0:
        return 0.5
    return _clamp((close - low) / rng, 0.0, 1.0)


def _body_ratio(open_: float, high: float, low: float, close: float) -> float:
    """Măsoară cât de mare este corpul lumânării față de range."""
    rng = high - low
    if rng <= 0:
        return 0.0
    return _clamp(abs(close - open_) / rng, 0.0, 1.0)


def _upper_wick_ratio(open_: float, high: float, close: float) -> float:
    """Măsoară wick-ul superior ca procent din preț."""
    top = max(open_, close)
    if top <= 0:
        return 0.0
    return max(0.0, (high - top) / top)


def _lower_wick_ratio(open_: float, low: float, close: float) -> float:
    """Măsoară wick-ul inferior ca procent din preț."""
    bottom = min(open_, close)
    if bottom <= 0:
        return 0.0
    return max(0.0, (bottom - low) / bottom)


def _ret_window(close: List[float], bars: int) -> float:
    """Calculează randamentul pe o fereastră de lumânări."""
    if len(close) < bars + 1:
        return 0.0
    return _pct(close[-bars - 1], close[-1])


def _largest_red_midpoint(data: Dict[str, List[float]], lookback: int = 10) -> float:
    """Găsește mijlocul celei mai puternice lumânări roșii recente."""
    opens = data.get("open", [])
    highs = data.get("high", [])
    lows = data.get("low", [])
    closes = data.get("close", [])
    if len(closes) < 3:
        return 0.0
    start = max(0, len(closes) - lookback)
    best_idx: Optional[int] = None
    best_body = 0.0
    for idx in range(start, len(closes) - 1):
        if closes[idx] < opens[idx]:
            body = opens[idx] - closes[idx]
            if body > best_body:
                best_body = body
                best_idx = idx
    if best_idx is None:
        return 0.0
    return (highs[best_idx] + lows[best_idx]) / 2.0


def _green_volume_share(data: Dict[str, List[float]], bars: int = 4) -> float:
    """Măsoară ce parte din volumul recent apare pe lumânări verzi."""
    opens = data.get("open", [])
    closes = data.get("close", [])
    qv = data.get("quote_vol", [])
    if len(closes) < 2 or not qv:
        return 0.0
    start = max(0, len(closes) - bars)
    total = sum(max(0.0, qv[i]) for i in range(start, len(closes)))
    if total <= 0:
        return 0.0
    green = sum(max(0.0, qv[i]) for i in range(start, len(closes)) if closes[i] >= opens[i])
    return _clamp(green / total, 0.0, 1.0)


def _red_volume_decay(data: Dict[str, List[float]]) -> float:
    """Compară presiunea volumului roșu recent cu presiunea roșie anterioară."""
    opens = data.get("open", [])
    closes = data.get("close", [])
    qv = data.get("quote_vol", [])
    if len(closes) < 12:
        return 1.0
    recent_idx = range(len(closes) - 4, len(closes))
    prev_idx = range(len(closes) - 10, len(closes) - 4)
    recent_red = sum(max(0.0, qv[i]) for i in recent_idx if closes[i] < opens[i])
    prev_red = sum(max(0.0, qv[i]) for i in prev_idx if closes[i] < opens[i])
    if prev_red <= 0:
        return 0.0 if recent_red <= 0 else 1.0
    return recent_red / prev_red


def _seller_control_loss(data: Dict[str, List[float]], metrics: Dict[str, Any]) -> Dict[str, Any]:
    """Detectează dacă vânzătorii pierd controlul după o scădere.

    Nu caută doar candle verde. Caută eșecul continuării dumpului: red volume decay,
    închideri mai sus în range, low recent apărat și revenire deasupra unei zone pierdute.
    """
    opens = data.get("open", [])
    highs = data.get("high", [])
    lows = data.get("low", [])
    closes = data.get("close", [])
    if len(closes) < 16:
        return {"state": "unknown", "score": 0, "reasons": ["insufficient_history_for_seller_control"]}

    last_o, last_h, last_l, last_c = opens[-1], highs[-1], lows[-1], closes[-1]
    close_pos = _candle_position(last_o, last_h, last_l, last_c)
    lower_wick = _lower_wick_ratio(last_o, last_l, last_c)
    upper_wick = _upper_wick_ratio(last_o, last_h, last_c)
    red_decay = _red_volume_decay(data)
    recent_low = min(lows[-8:])
    prior_low = min(lows[-16:-8]) if len(lows) >= 16 else recent_low
    low_not_breaking = recent_low >= prior_low * 0.997
    close_above_recent_mid = last_c > (max(highs[-8:]) + min(lows[-8:])) / 2.0
    close_above_ema9 = last_c > _ema(closes[-12:], 9)
    green_share = _green_volume_share(data, 4)

    score = 0
    reasons: List[str] = []
    if red_decay <= 0.55:
        score += 2
        reasons.append("red_sell_volume_decayed")
    elif red_decay <= 0.85:
        score += 1
        reasons.append("red_sell_volume_moderated")
    if low_not_breaking:
        score += 2
        reasons.append("recent_low_defended")
    if close_pos >= 0.62:
        score += 1
        reasons.append("close_in_upper_range")
    if lower_wick > upper_wick and lower_wick >= 0.002:
        score += 1
        reasons.append("lower_wick_absorption")
    if close_above_recent_mid:
        score += 1
        reasons.append("reclaimed_recent_range_midpoint")
    if close_above_ema9:
        score += 1
        reasons.append("reclaimed_micro_ema")
    if green_share >= 0.55:
        score += 1
        reasons.append("recent_volume_on_green_candles")

    if score >= 7:
        state = "strong"
    elif score >= 5:
        state = "constructive"
    elif score >= 3:
        state = "fragile"
    else:
        state = "not_lost"
    return {
        "state": state,
        "score": score,
        "reasons": reasons,
        "red_volume_decay": red_decay,
        "close_position": close_pos,
        "lower_wick": lower_wick,
        "upper_wick": upper_wick,
        "green_volume_share": green_share,
        "low_not_breaking": low_not_breaking,
    }


def _reclaim_quality(data: Dict[str, List[float]]) -> Dict[str, Any]:
    """Evaluează dacă prețul a recuperat o zonă tehnică pierdută, nu doar a sărit."""
    closes = data.get("close", [])
    highs = data.get("high", [])
    lows = data.get("low", [])
    if len(closes) < 16:
        return {"state": "unknown", "score": 0, "reasons": ["insufficient_history_for_reclaim"]}
    last_c = closes[-1]
    ema9 = _ema(closes[-12:], 9)
    local_mid = (max(highs[-12:]) + min(lows[-12:])) / 2.0
    red_mid = _largest_red_midpoint(data, 12)
    prior_high = max(highs[-9:-1]) if len(highs) >= 10 else 0.0

    score = 0
    reasons: List[str] = []
    if ema9 > 0 and last_c > ema9:
        score += 1
        reasons.append("reclaim_ema9")
    if local_mid > 0 and last_c > local_mid:
        score += 1
        reasons.append("reclaim_local_mid")
    if red_mid > 0 and last_c > red_mid:
        score += 2
        reasons.append("reclaim_breakdown_candle_mid")
    if prior_high > 0 and last_c > prior_high:
        score += 2
        reasons.append("micro_breakout_reclaim")

    if score >= 4:
        state = "strong"
    elif score >= 2:
        state = "constructive"
    elif score >= 1:
        state = "weak"
    else:
        state = "missing"
    return {"state": state, "score": score, "reasons": reasons, "ema9": ema9, "local_mid": local_mid, "red_mid": red_mid}


def _volume_quality(data: Dict[str, List[float]], metrics: Dict[str, Any], qv24h: float, trade_qv24h: float) -> Dict[str, Any]:
    """Interpretează volumul contextual: participare reală vs volum pe respingere."""
    opens = data.get("open", [])
    highs = data.get("high", [])
    lows = data.get("low", [])
    closes = data.get("close", [])
    if len(closes) < 5:
        return {"state": "unknown", "reasons": ["insufficient_history_for_volume_quality"]}
    green_share = _green_volume_share(data, 4)
    last_pos = _candle_position(opens[-1], highs[-1], lows[-1], closes[-1])
    upper_wick = _upper_wick_ratio(opens[-1], highs[-1], closes[-1])
    vol_ratio = float(metrics.get("vol_ratio", 0.0) or 0.0)
    vol_ratio_2bars = float(metrics.get("vol_ratio_2bars", 0.0) or 0.0)
    best_recent = max(vol_ratio, vol_ratio_2bars)

    reasons: List[str] = []
    rejection_volume = best_recent >= 0.75 and upper_wick >= 0.010 and last_pos < 0.55
    if rejection_volume:
        reasons.append("volume_appears_on_rejection")
        return {
            "state": "rejection",
            "reasons": reasons,
            "green_share": green_share,
            "best_recent": best_recent,
            "last_close_position": last_pos,
            "upper_wick": upper_wick,
        }

    absolute_liquid = qv24h >= 1_000_000 and trade_qv24h >= 500_000
    if best_recent >= 1.25 and green_share >= 0.50 and last_pos >= 0.55:
        state = "strong"
        reasons.append("relative_volume_constructive")
    elif best_recent >= 0.75 and (green_share >= 0.52 or last_pos >= 0.65):
        state = "constructive"
        reasons.append("moderate_volume_with_constructive_close")
    elif absolute_liquid and green_share >= 0.45 and last_pos >= 0.62:
        state = "quiet_absorption"
        reasons.append("low_intrabar_volume_but_absolute_liquidity_and_clean_close")
    elif absolute_liquid:
        state = "dormant_liquid"
        reasons.append("absolute_liquidity_ok_but_intrabar_volume_dormant")
    else:
        state = "weak"
        reasons.append("volume_not_confirmed")

    return {
        "state": state,
        "reasons": reasons,
        "green_share": green_share,
        "best_recent": best_recent,
        "last_close_position": last_pos,
        "upper_wick": upper_wick,
        "absolute_liquid": absolute_liquid,
    }


def _pair_confirmation(scan_data: Dict[str, List[float]], trade_data: Optional[Dict[str, List[float]]]) -> Dict[str, Any]:
    """Compară structura USDT cu structura USDC pentru a evita execuții pe pair mort/divergent."""
    scan_close = scan_data.get("close", [])
    if not trade_data:
        return {"state": "unknown", "reasons": ["trade_pair_klines_not_loaded"]}
    trade_close = trade_data.get("close", [])
    if len(scan_close) < 5 or len(trade_close) < 5:
        return {"state": "unknown", "reasons": ["insufficient_trade_pair_history"]}
    scan_30m = _ret_window(scan_close, 2)
    scan_1h = _ret_window(scan_close, 4)
    trade_30m = _ret_window(trade_close, 2)
    trade_1h = _ret_window(trade_close, 4)
    reasons: List[str] = []

    if trade_30m >= max(0.0015, scan_30m * 0.35) and trade_1h >= -0.002:
        state = "confirmed"
        reasons.append("usdc_pair_participates_in_reversal")
    elif trade_30m >= -0.001 and trade_1h >= -0.004:
        state = "acceptable"
        reasons.append("usdc_pair_not_divergent")
    elif scan_30m > 0.006 and trade_30m < -0.002:
        state = "divergent"
        reasons.append("usdt_reversal_not_confirmed_by_usdc")
    else:
        state = "weak"
        reasons.append("usdc_pair_confirmation_weak")

    return {
        "state": state,
        "reasons": reasons,
        "scan_30m": scan_30m,
        "scan_1h": scan_1h,
        "trade_30m": trade_30m,
        "trade_1h": trade_1h,
    }


def _fake_bounce_risk(metrics: Dict[str, Any], seller: Dict[str, Any], reclaim: Dict[str, Any], volume: Dict[str, Any], pair: Dict[str, Any]) -> Dict[str, Any]:
    """Detectează bounce-urile care arată bine pe o singură lumânare, dar nu au suport real."""
    risk_points = 0
    reasons: List[str] = []
    if not bool(metrics.get("breakout", False)):
        risk_points += 1
        reasons.append("no_micro_breakout")
    if not bool(metrics.get("higher_low", False)):
        risk_points += 1
        reasons.append("no_confirmed_higher_low")
    if float(metrics.get("clean", 0.0) or 0.0) < 0.43:
        risk_points += 1
        reasons.append("messy_candle_structure")
    if float(metrics.get("upper_wick", 0.0) or 0.0) > 0.012:
        risk_points += 2
        reasons.append("upper_wick_rejection")
    if float(metrics.get("dist_from_low_2h", 0.0) or 0.0) > 0.052 and reclaim.get("state") in {"missing", "weak"}:
        risk_points += 2
        reasons.append("already_far_from_low_without_reclaim")
    if volume.get("state") in {"weak", "rejection"}:
        risk_points += 1
        reasons.append(f"volume_{volume.get('state')}")
    if pair.get("state") == "divergent":
        risk_points += 3
        reasons.append("analysis_trade_pair_divergent")
    elif pair.get("state") == "weak":
        risk_points += 1
        reasons.append("trade_pair_weak")
    if seller.get("state") in {"not_lost", "unknown"}:
        risk_points += 1
        reasons.append("seller_control_not_clearly_lost")

    if risk_points >= 5:
        state = "high"
    elif risk_points >= 3:
        state = "moderate"
    elif risk_points >= 1:
        state = "low"
    else:
        state = "very_low"
    return {"state": state, "points": risk_points, "reasons": reasons}


def build_detection_profile(
    scan_data: Dict[str, List[float]],
    metrics: Dict[str, Any],
    status: str,
    qv24h: float,
    trade_qv24h: float,
    trade_data: Optional[Dict[str, List[float]]] = None,
) -> Dict[str, Any]:
    """Construiește profilul avansat de detecție pentru un candidat.

    Profilul răspunde la întrebarea: cumpărătorii au preluat controlul sau vedem
    doar un bounce vizual? Nu returnează un scor final de strategie; returnează
    componente explicabile și o stare de readiness.
    """
    seller = _seller_control_loss(scan_data, metrics)
    reclaim = _reclaim_quality(scan_data)
    volume = _volume_quality(scan_data, metrics, qv24h, trade_qv24h)
    pair = _pair_confirmation(scan_data, trade_data)
    fake = _fake_bounce_risk(metrics, seller, reclaim, volume, pair)

    reasons: List[str] = []
    block_reasons: List[str] = []
    if seller.get("state") in {"strong", "constructive"}:
        reasons.append("seller_control_loss_detected")
    else:
        block_reasons.append("seller_control_not_lost_enough")
    if reclaim.get("state") in {"strong", "constructive"}:
        reasons.append("price_reclaimed_lost_zone")
    else:
        block_reasons.append("reclaim_not_confirmed")
    if volume.get("state") in {"strong", "constructive", "quiet_absorption"}:
        reasons.append(f"volume_quality_{volume.get('state')}")
    elif volume.get("state") == "dormant_liquid":
        reasons.append("liquid_but_quiet_volume_requires_maturity")
    else:
        block_reasons.append(f"volume_quality_{volume.get('state')}")
    if pair.get("state") in {"confirmed", "acceptable", "unknown"}:
        reasons.append(f"pair_confirmation_{pair.get('state')}")
    else:
        block_reasons.append(f"pair_confirmation_{pair.get('state')}")
    if fake.get("state") in {"high", "moderate"}:
        block_reasons.append(f"fake_bounce_risk_{fake.get('state')}")
    else:
        reasons.append(f"fake_bounce_risk_{fake.get('state')}")

    if fake.get("state") == "high" or pair.get("state") == "divergent":
        readiness = "not_ready"
        phase = "fake_bounce_risk"
    elif status == "Confirmed Reversal" and seller.get("state") in {"strong", "constructive"} and pair.get("state") != "weak":
        readiness = "high_confidence_ready"
        phase = "confirmed_control_shift"
    elif seller.get("state") == "strong" and reclaim.get("state") in {"strong", "constructive"} and fake.get("state") in {"very_low", "low"}:
        readiness = "high_confidence_ready"
        phase = "seller_absorption_reclaim"
    elif (
        seller.get("state") in {"strong", "constructive"}
        and volume.get("state") in {"quiet_absorption", "dormant_liquid"}
        and pair.get("state") in {"confirmed", "acceptable", "unknown"}
        and fake.get("state") in {"very_low", "low", "moderate"}
    ):
        # V17: absența unui reclaim clasic nu blochează automat un setup care
        # arată absorbție lichidă și supraviețuiește după alertă. Cumpărarea
        # rămâne controlată de lifecycle, unde este cerut drift pozitiv.
        readiness = "watch"
        phase = "quiet_absorption_continuation"
    elif seller.get("state") in {"strong", "constructive"} and reclaim.get("state") != "missing" and fake.get("state") != "high":
        readiness = "ready"
        phase = "maturing_control_shift"
    elif seller.get("state") in {"fragile", "constructive"} or volume.get("state") == "dormant_liquid":
        readiness = "watch"
        phase = "needs_survival_confirmation"
    else:
        readiness = "not_ready"
        phase = "weak_bounce"

    rank = {"not_ready": 0, "watch": 1, "ready": 2, "high_confidence_ready": 3}.get(readiness, 0)
    return {
        "phase": phase,
        "entry_readiness": readiness,
        "readiness_rank": rank,
        "reasons": reasons,
        "block_reasons": block_reasons,
        "seller_control": seller,
        "reclaim_quality": reclaim,
        "volume_quality": volume,
        "pair_confirmation": pair,
        "fake_bounce_risk": fake,
    }




def _compression_profile(data: Dict[str, List[float]]) -> Dict[str, Any]:
    """Măsoară dacă piața a stat suficient de comprimată înainte de impuls.

    Pentru Fresh Momentum Ignition nu vrem pump urmărit târziu. Vrem o fază în care
    prețul a fost relativ controlat, apoi apare ruperea structurii locale.
    """
    highs = data.get("high", [])
    lows = data.get("low", [])
    closes = data.get("close", [])
    if len(closes) < 24 or closes[-1] <= 0:
        return {"state": "unknown", "score": 0, "reasons": ["insufficient_history_for_compression"]}
    last_c = closes[-1]
    recent_range = (max(highs[-8:]) - min(lows[-8:])) / last_c if last_c > 0 else 0.0
    prior_range = (max(highs[-24:-8]) - min(lows[-24:-8])) / last_c if last_c > 0 else 0.0
    range_contracting = prior_range > 0 and recent_range <= prior_range * 0.85
    not_overexpanded = recent_range <= 0.045
    closes_tight = (max(closes[-8:-2]) - min(closes[-8:-2])) / last_c <= 0.030 if len(closes) >= 10 and last_c > 0 else False
    score = 0
    reasons: List[str] = []
    if range_contracting:
        score += 2
        reasons.append("range_contracting_before_ignition")
    if not_overexpanded:
        score += 1
        reasons.append("recent_range_not_overexpanded")
    if closes_tight:
        score += 1
        reasons.append("recent_closes_compressed")
    if score >= 3:
        state = "compressed"
    elif score >= 2:
        state = "acceptable"
    else:
        state = "loose"
    return {
        "state": state,
        "score": score,
        "reasons": reasons,
        "recent_range": recent_range,
        "prior_range": prior_range,
        "range_contracting": range_contracting,
    }


def _ignition_impulse_quality(data: Dict[str, List[float]], metrics: Dict[str, Any], params: Dict[str, Any]) -> Dict[str, Any]:
    """Evaluează dacă impulsul este proaspăt, controlat și nu deja consumat."""
    opens = data.get("open", [])
    highs = data.get("high", [])
    lows = data.get("low", [])
    closes = data.get("close", [])
    if len(closes) < 16:
        return {"state": "unknown", "score": 0, "reasons": ["insufficient_history_for_ignition_impulse"]}
    f3h = float(metrics.get("f3h", 0.0) or 0.0)
    f1h = float(metrics.get("f1h", 0.0) or 0.0)
    f30m = float(metrics.get("f30m", 0.0) or 0.0)
    upper_wick = float(metrics.get("upper_wick", 0.0) or 0.0)
    clean = float(metrics.get("clean", 0.0) or 0.0)
    last_pos = _candle_position(opens[-1], highs[-1], lows[-1], closes[-1])
    reasons: List[str] = []
    score = 0
    if f1h >= float(params.get("min_1h_pct", 0.0045)):
        score += 2
        reasons.append("one_hour_momentum_appeared")
    if f30m >= float(params.get("min_30m_pct", 0.0035)):
        score += 2
        reasons.append("thirty_minute_ignition_confirmed")
    if -0.010 <= f3h <= float(params.get("max_3h_pct", 0.045)):
        score += 1
        reasons.append("not_deep_reversal_not_overextended_3h")
    if bool(metrics.get("breakout", False)):
        score += 2
        reasons.append("fresh_local_high_break")
    if bool(metrics.get("higher_low", False)):
        score += 1
        reasons.append("micro_higher_low_present")
    if clean >= 0.45 and last_pos >= 0.58:
        score += 1
        reasons.append("clean_constructive_close")
    if upper_wick <= float(params.get("max_upper_wick", 0.010)):
        score += 1
        reasons.append("no_aggressive_upper_wick")
    if f30m > 0.030 or f3h > float(params.get("max_3h_pct", 0.045)):
        score -= 3
        reasons.append("ignition_already_too_extended")
    if upper_wick > float(params.get("max_upper_wick", 0.010)) * 1.4:
        score -= 2
        reasons.append("late_wick_rejection_risk")

    if score >= 8:
        state = "strong"
    elif score >= 6:
        state = "constructive"
    elif score >= 4:
        state = "watch"
    else:
        state = "weak"
    return {"state": state, "score": score, "reasons": reasons, "last_close_position": last_pos}


def build_ignition_profile(
    scan_data: Dict[str, List[float]],
    metrics: Dict[str, Any],
    qv24h: float,
    trade_qv24h: float,
    trade_data: Optional[Dict[str, List[float]]] = None,
    params: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Construiește profilul Fresh Momentum Ignition.

    Aceasta este a doua strategie de mișcare, separată de reversal. Caută momente
    în care o monedă iese din compresie/lateralizare și cumpărătorii apar înainte
    ca moneda să fie deja top mover evident. Nu cumpără orice creștere; cere
    structură, participare USDC și absența respingerii agresive.
    """
    params = params or {}
    seller = _seller_control_loss(scan_data, metrics)
    reclaim = _reclaim_quality(scan_data)
    volume = _volume_quality(scan_data, metrics, qv24h, trade_qv24h)
    pair = _pair_confirmation(scan_data, trade_data)
    compression = _compression_profile(scan_data)
    impulse = _ignition_impulse_quality(scan_data, metrics, params)
    fake = _fake_bounce_risk(metrics, seller, reclaim, volume, pair)

    score = int(compression.get("score", 0) or 0) + int(impulse.get("score", 0) or 0)
    reasons: List[str] = []
    block_reasons: List[str] = []
    for component in (compression, impulse, volume, pair, reclaim):
        reasons.extend([str(x) for x in component.get("reasons", [])])

    if volume.get("state") in {"rejection", "weak"}:
        block_reasons.append(f"volume_quality_{volume.get('state')}")
    if pair.get("state") in {"weak", "divergent"}:
        block_reasons.append(f"pair_confirmation_{pair.get('state')}")
    if fake.get("state") == "high":
        block_reasons.append("high_fake_bounce_risk")
    if impulse.get("state") == "weak":
        block_reasons.append("impulse_not_constructive")
    if compression.get("state") == "loose" and reclaim.get("state") in {"missing", "weak"}:
        block_reasons.append("no_compression_or_reclaim_edge")

    is_candidate = (
        score >= float(params.get("min_score", 7.0))
        and impulse.get("state") in {"constructive", "strong"}
        and volume.get("state") in {"quiet_absorption", "dormant_liquid", "constructive", "strong"}
        and pair.get("state") in {"confirmed", "acceptable"}
        and fake.get("state") in {"very_low", "low", "moderate"}
        and not block_reasons
    )

    if not is_candidate:
        readiness = "not_ready" if block_reasons else "watch"
        phase = "ignition_shadow_watch" if not block_reasons else "ignition_blocked"
    elif impulse.get("state") == "strong" and compression.get("state") in {"compressed", "acceptable"} and fake.get("state") in {"very_low", "low"}:
        readiness = "ready"
        phase = "fresh_momentum_ignition"
    else:
        readiness = "watch"
        phase = "ignition_needs_survival_confirmation"

    rank = {"not_ready": 0, "watch": 1, "ready": 2, "high_confidence_ready": 3}.get(readiness, 0)
    return {
        "phase": phase,
        "entry_readiness": readiness,
        "readiness_rank": rank,
        "is_candidate": is_candidate,
        "ignition_score": score,
        "reasons": reasons,
        "block_reasons": block_reasons,
        "seller_control": seller,
        "reclaim_quality": reclaim,
        "volume_quality": volume,
        "pair_confirmation": pair,
        "fake_bounce_risk": fake,
        "compression": compression,
        "ignition_impulse": impulse,
        "opportunity_type": "fresh_momentum_ignition",
    }




def _reclaim_continuation_structure(data: Dict[str, List[float]], metrics: Dict[str, Any], params: Dict[str, Any]) -> Dict[str, Any]:
    """Evaluează dacă un reclaim local are follow-through real, nu doar etichetă.

    Reclaim Continuation caută o mișcare diferită de reversal: piața recuperează o
    zonă pierdută sau un high local, apoi încearcă să continue. Partea atipică este
    că nu cumpărăm simplu breakout-ul; verificăm dacă zona recuperată este ținută,
    dacă pullback-ul este controlat și dacă impulsul nu este deja epuizat.
    """
    opens = data.get("open", [])
    highs = data.get("high", [])
    lows = data.get("low", [])
    closes = data.get("close", [])
    if len(closes) < 28:
        return {"state": "unknown", "score": 0, "reasons": ["insufficient_history_for_reclaim_continuation"]}

    last_o, last_h, last_l, last_c = opens[-1], highs[-1], lows[-1], closes[-1]
    if last_c <= 0:
        return {"state": "unknown", "score": 0, "reasons": ["invalid_last_close_for_reclaim_continuation"]}

    f3h = float(metrics.get("f3h", 0.0) or 0.0)
    f1h = float(metrics.get("f1h", 0.0) or 0.0)
    f30m = float(metrics.get("f30m", 0.0) or 0.0)
    upper_wick = float(metrics.get("upper_wick", 0.0) or 0.0)
    clean = float(metrics.get("clean", 0.0) or 0.0)
    breakout = bool(metrics.get("breakout", False))
    higher_low = bool(metrics.get("higher_low", False))

    ema9 = _ema(closes[-16:], 9)
    ema21 = _ema(closes[-28:], 21)
    prior_high = max(highs[-14:-2]) if len(highs) >= 16 else 0.0
    reclaim_level = max(x for x in [ema9, ema21, prior_high] if x > 0) if any(x > 0 for x in [ema9, ema21, prior_high]) else 0.0
    recent_high = max(highs[-8:]) if highs else last_c
    recent_pullback_from_high = max(0.0, (recent_high - last_c) / last_c)
    close_position = _candle_position(last_o, last_h, last_l, last_c)
    body = _body_ratio(last_o, last_h, last_l, last_c)
    reclaimed_prior_high = prior_high > 0 and last_c > prior_high * 0.999
    held_reclaim_zone = reclaim_level > 0 and min(lows[-3:]) >= reclaim_level * (1.0 - float(params.get("hold_buffer_pct", 0.0045)))
    ema_stack_constructive = ema9 > 0 and ema21 > 0 and last_c > ema9 and ema9 >= ema21 * 0.998
    not_overextended = f3h <= float(params.get("max_3h_pct", 0.085)) and recent_pullback_from_high <= float(params.get("max_pullback_from_high_pct", 0.018))

    score = 0
    reasons: List[str] = []
    if reclaimed_prior_high:
        score += 3
        reasons.append("prior_local_high_reclaimed")
    if breakout:
        score += 2
        reasons.append("fresh_micro_breakout_after_reclaim")
    if held_reclaim_zone:
        score += 3
        reasons.append("reclaim_zone_held_on_recent_lows")
    if ema_stack_constructive:
        score += 2
        reasons.append("price_holding_above_ema_stack")
    if higher_low:
        score += 1
        reasons.append("micro_higher_low_supports_continuation")
    if f1h >= float(params.get("min_1h_pct", 0.0035)):
        score += 1
        reasons.append("one_hour_follow_through_positive")
    if f30m >= float(params.get("min_30m_pct", 0.0025)):
        score += 1
        reasons.append("thirty_minute_follow_through_positive")
    if close_position >= 0.58 and body >= 0.35:
        score += 1
        reasons.append("constructive_close_after_reclaim")
    if clean >= 0.45:
        score += 1
        reasons.append("recent_candles_clean_enough")
    if upper_wick <= float(params.get("max_upper_wick", 0.011)):
        score += 1
        reasons.append("no_aggressive_reclaim_rejection")

    if f3h > float(params.get("max_3h_pct", 0.085)):
        score -= 3
        reasons.append("reclaim_continuation_already_overextended_3h")
    if recent_pullback_from_high > float(params.get("max_pullback_from_high_pct", 0.018)):
        score -= 2
        reasons.append("lost_too_much_from_recent_high_after_reclaim")
    if upper_wick > float(params.get("max_upper_wick", 0.011)) * 1.45:
        score -= 2
        reasons.append("upper_wick_rejects_reclaim")
    if f30m < -0.001:
        score -= 2
        reasons.append("short_term_follow_through_negative")

    if score >= 10:
        state = "strong"
    elif score >= 7:
        state = "constructive"
    elif score >= 4:
        state = "watch"
    else:
        state = "weak"

    return {
        "state": state,
        "score": score,
        "reasons": reasons,
        "prior_high": prior_high,
        "reclaim_level": reclaim_level,
        "ema9": ema9,
        "ema21": ema21,
        "recent_pullback_from_high": recent_pullback_from_high,
        "close_position": close_position,
        "held_reclaim_zone": held_reclaim_zone,
        "reclaimed_prior_high": reclaimed_prior_high,
        "ema_stack_constructive": ema_stack_constructive,
        "not_overextended": not_overextended,
    }


def build_reclaim_continuation_profile(
    scan_data: Dict[str, List[float]],
    metrics: Dict[str, Any],
    qv24h: float,
    trade_qv24h: float,
    trade_data: Optional[Dict[str, List[float]]] = None,
    params: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Construiește profilul live pentru Reclaim Continuation.

    Aceasta este a treia cale de oportunitate, separată de reversal și de Fresh
    Momentum Ignition. Caută moneda care a recuperat o structură locală și nu a
    pierdut-o imediat. Este gândită pentru mișcări de tip EDEN/WLD/MEME observate
    în radar: continuare după reclaim, nu bounce inițial și nu impuls verde simplu.
    """
    params = params or {}
    seller = _seller_control_loss(scan_data, metrics)
    reclaim = _reclaim_quality(scan_data)
    volume = _volume_quality(scan_data, metrics, qv24h, trade_qv24h)
    pair = _pair_confirmation(scan_data, trade_data)
    fake = _fake_bounce_risk(metrics, seller, reclaim, volume, pair)
    structure = _reclaim_continuation_structure(scan_data, metrics, params)

    reasons: List[str] = []
    block_reasons: List[str] = []
    for component in (reclaim, structure, volume, pair, seller):
        reasons.extend([str(x) for x in component.get("reasons", [])])

    if reclaim.get("state") not in {"constructive", "strong"}:
        block_reasons.append(f"reclaim_quality_{reclaim.get('state')}")
    if structure.get("state") == "weak":
        block_reasons.append("reclaim_follow_through_weak")
    if volume.get("state") in {"weak", "rejection"}:
        block_reasons.append(f"volume_quality_{volume.get('state')}")
    if pair.get("state") in {"weak", "divergent"}:
        block_reasons.append(f"pair_confirmation_{pair.get('state')}")
    if fake.get("state") == "high":
        block_reasons.append("high_fake_bounce_risk")
    if seller.get("state") in {"not_lost", "unknown"}:
        block_reasons.append("seller_control_not_supportive_for_reclaim")

    continuation_score = int(structure.get("score", 0) or 0) + int(reclaim.get("score", 0) or 0)
    is_candidate = (
        continuation_score >= float(params.get("min_score", 9.0))
        and structure.get("state") in {"constructive", "strong"}
        and reclaim.get("state") in {"constructive", "strong"}
        and seller.get("state") in {"fragile", "constructive", "strong"}
        and volume.get("state") in {"dormant_liquid", "quiet_absorption", "constructive", "strong"}
        and pair.get("state") in {"confirmed", "acceptable"}
        and fake.get("state") in {"very_low", "low", "moderate"}
        and not block_reasons
    )

    if not is_candidate:
        readiness = "not_ready" if block_reasons else "watch"
        phase = "reclaim_continuation_shadow_watch" if not block_reasons else "reclaim_continuation_blocked"
    elif structure.get("state") == "strong" and fake.get("state") in {"very_low", "low"} and pair.get("state") == "confirmed":
        readiness = "ready"
        phase = "reclaim_continuation_controlled_break"
    else:
        readiness = "watch"
        phase = "reclaim_continuation_needs_survival_confirmation"

    rank = {"not_ready": 0, "watch": 1, "ready": 2, "high_confidence_ready": 3}.get(readiness, 0)
    return {
        "phase": phase,
        "entry_readiness": readiness,
        "readiness_rank": rank,
        "is_candidate": is_candidate,
        "reclaim_continuation_score": continuation_score,
        "reasons": reasons,
        "block_reasons": block_reasons,
        "seller_control": seller,
        "reclaim_quality": reclaim,
        "volume_quality": volume,
        "pair_confirmation": pair,
        "fake_bounce_risk": fake,
        "reclaim_continuation_structure": structure,
        "opportunity_type": "reclaim_continuation",
    }

def classify_movement_context(
    metrics: Dict[str, Any],
    status: str,
    profile: Dict[str, Any],
    qv24h: float,
    trade_qv24h: float,
) -> Dict[str, Any]:
    """Clasifică tipul de mișcare observat fără să modifice decizia de buy.

    Rolul acestei rubrici este de audit și cercetare: arată ce familie de mișcare
    vede botul în piață, inclusiv pentru monede care nu sunt încă semnale reale.
    Nu relaxează filtre, nu crește numărul de trade-uri și nu schimbă sizing-ul.
    """
    f3h = float(metrics.get("f3h", 0.0) or 0.0)
    f2h = float(metrics.get("f2h", 0.0) or 0.0)
    f1h = float(metrics.get("f1h", 0.0) or 0.0)
    f30m = float(metrics.get("f30m", 0.0) or 0.0)
    vol_ratio = float(metrics.get("vol_ratio", 0.0) or 0.0)
    vol_ratio_2bars = float(metrics.get("vol_ratio_2bars", 0.0) or 0.0)
    upper_wick = float(metrics.get("upper_wick", 0.0) or 0.0)
    dist_from_low = float(metrics.get("dist_from_low_2h", 0.0) or 0.0)
    breakout = bool(metrics.get("breakout", False))
    higher_low = bool(metrics.get("higher_low", False))

    seller = str((profile.get("seller_control") or {}).get("state", "unknown"))
    reclaim = str((profile.get("reclaim_quality") or {}).get("state", "unknown"))
    volume = str((profile.get("volume_quality") or {}).get("state", "unknown"))
    pair = str((profile.get("pair_confirmation") or {}).get("state", "unknown"))
    fake = str((profile.get("fake_bounce_risk") or {}).get("state", "unknown"))
    readiness = str(profile.get("entry_readiness", "not_ready"))

    reasons: List[str] = []
    family = "unclassified"
    movement_type = "no_actionable_edge"
    stage = "observe_only"
    confidence = "low"
    next_focus = "none"

    if status in {"Confirmed Reversal", "Possible Reversal"}:
        family = "reversal"
        movement_type = "reversal_control_shift"
        stage = "signal" if readiness in {"ready", "high_confidence_ready"} else "maturing"
        next_focus = "reversal_already_covered"
        reasons.append("classified_by_existing_reversal_signal")
    elif status == "Fresh Momentum Ignition":
        family = "ignition"
        movement_type = "fresh_momentum_ignition"
        stage = "signal" if readiness in {"ready", "high_confidence_ready"} else "maturing"
        next_focus = "fresh_ignition_current_development"
        reasons.append("classified_by_fresh_ignition_signal")
    elif status == "Reclaim Continuation":
        family = "continuation"
        movement_type = "reclaim_continuation"
        stage = "signal" if readiness in {"ready", "high_confidence_ready"} else "maturing"
        next_focus = "reclaim_continuation_current_development"
        reasons.append("classified_by_reclaim_continuation_signal")
    elif fake == "high" or (upper_wick > 0.015 and dist_from_low > 0.045):
        family = "risk"
        movement_type = "fake_bounce_or_exhaustion"
        stage = "avoid_or_cooldown"
        next_focus = "avoidance_logic"
        reasons.append("rejection_or_exhaustion_risk_dominant")
    elif (
        seller in {"strong", "constructive"}
        and volume in {"quiet_absorption", "dormant_liquid"}
        and pair in {"confirmed", "acceptable", "unknown"}
        and f1h > 0
        and f30m > 0
        and fake in {"very_low", "low", "moderate"}
    ):
        family = "absorption"
        movement_type = "quiet_absorption_direct_run"
        stage = "shadow_candidate"
        next_focus = "quiet_absorption_continuation"
        reasons.append("seller_control_and_quiet_liquid_absorption")
    elif (
        reclaim in {"strong", "constructive"}
        and seller in {"strong", "constructive", "fragile"}
        and f1h > 0
        and f30m > 0
        and fake in {"very_low", "low", "moderate"}
    ):
        family = "continuation"
        movement_type = "reclaim_continuation"
        stage = "shadow_candidate"
        next_focus = "reclaim_continuation_candidate"
        reasons.append("price_reclaimed_local_structure")
    elif (
        f1h >= 0.004
        and f30m >= 0.003
        and -0.012 <= f3h <= 0.045
        and upper_wick <= 0.012
        and fake in {"very_low", "low", "moderate", "unknown"}
    ):
        family = "ignition_watch"
        movement_type = "fresh_momentum_watch"
        stage = "shadow_candidate"
        next_focus = "fresh_ignition_thresholds"
        reasons.append("positive_short_term_impulse_without_reversal_core")
    elif (
        f3h <= -0.015
        and f2h > f3h
        and f1h >= -0.001
        and f30m >= 0.002
    ):
        family = "pre_reversal"
        movement_type = "pre_reversal_absorption"
        stage = "early_watch"
        next_focus = "reversal_maturity_watch"
        reasons.append("dump_pressure_decaying_before_full_signal")
    elif (
        qv24h >= 1_000_000
        and trade_qv24h >= 350_000
        and max(vol_ratio, vol_ratio_2bars) >= 0.65
        and f30m > 0
    ):
        family = "volume_rotation"
        movement_type = "volume_rotation_watch"
        stage = "shadow_candidate"
        next_focus = "volume_rotation_research"
        reasons.append("liquid_symbol_with_recent_relative_volume")
    else:
        family = "none"
        movement_type = "no_actionable_edge"
        stage = "ignore"
        next_focus = "none"
        reasons.append("no_distinct_movement_family_detected")

    if status in {"Confirmed Reversal", "Fresh Momentum Ignition", "Reclaim Continuation"} and readiness in {"ready", "high_confidence_ready"}:
        confidence = "high"
    elif status == "Possible Reversal" and readiness in {"ready", "high_confidence_ready"}:
        confidence = "medium_high"
    elif movement_type in {"quiet_absorption_direct_run", "reclaim_continuation", "fresh_momentum_watch"}:
        confidence = "medium" if pair in {"confirmed", "acceptable"} and fake in {"very_low", "low", "moderate"} else "low_medium"
    elif movement_type in {"pre_reversal_absorption", "volume_rotation_watch"}:
        confidence = "exploratory"
    elif movement_type == "fake_bounce_or_exhaustion":
        confidence = "risk_high"

    if breakout:
        reasons.append("local_breakout_present")
    if higher_low:
        reasons.append("micro_higher_low_present")
    if volume in {"rejection", "weak"}:
        reasons.append(f"volume_quality_{volume}")
    if pair in {"weak", "divergent"}:
        reasons.append(f"pair_confirmation_{pair}")

    return {
        "movement_family": family,
        "movement_type": movement_type,
        "movement_stage": stage,
        "movement_confidence": confidence,
        "movement_next_focus": next_focus,
        "movement_reasons": reasons[:8],
        "movement_summary": f"{movement_type} | {stage} | {confidence}",
    }


def evaluate_alert_lifecycle(
    alert: Dict[str, Any],
    current_price: float,
    status: str,
    profile: Dict[str, Any],
    now: float,
    min_age_sec: float,
    min_cycles: int,
    max_adverse_drift: float,
    high_confidence_immediate: bool,
    deteriorated_recovery_drift: float = 0.0040,
    deteriorated_recovery_cycles: int = 2,
    quiet_absorption_ready_drift: float = 0.0050,
    quiet_absorption_min_cycles: int = 3,
    buy_ready_hysteresis_enabled: bool = True,
    buy_ready_soft_exit_grace_sec: float = 30.0,
    buy_ready_soft_exit_confirm_cycles: int = 2,
) -> Dict[str, Any]:
    """Actualizează maturitatea unei alerte lente după detecție.

    Notă arhitecturală V8.16: acesta NU este Movement Lifecycle Gate-ul
    executabil de pre-buy. Este doar state machine-ul alertelor lente
    (WATCHING/MATURING/BUY_READY/DETERIORATED). Gate-ul canonic pentru faza
    reală a mișcării și BUY/WAIT/REJECT este `tekel_lifecycle_gate.evaluate_lifecycle_gate`.
    """
    first_seen = float(alert.get("first_seen_ts", now) or now)
    first_price = float(alert.get("first_price", current_price) or current_price)
    cycles = int(alert.get("cycles_seen", 0) or 0) + 1
    age_sec = max(0.0, now - first_seen)
    drift = _pct(first_price, current_price) if first_price > 0 and current_price > 0 else 0.0
    min_drift = min(float(alert.get("min_drift_from_first", drift) or drift), drift)
    max_drift = max(float(alert.get("max_drift_from_first", drift) or drift), drift)
    readiness = str(profile.get("entry_readiness", "not_ready"))
    phase = str(profile.get("phase", "unknown"))
    fake_state = str(profile.get("fake_bounce_risk", {}).get("state", "unknown"))
    pair_state = str(profile.get("pair_confirmation", {}).get("state", "unknown"))
    seller_state = str(profile.get("seller_control", {}).get("state", "unknown"))
    volume_state = str(profile.get("volume_quality", {}).get("state", "unknown"))
    reclaim_state = str(profile.get("reclaim_quality", {}).get("state", "unknown"))
    previous_state = str(alert.get("alert_state", "NEW"))

    deteriorated = (
        drift <= max_adverse_drift or
        fake_state == "high" or
        pair_state == "divergent" or
        status not in {"Confirmed Reversal", "Possible Reversal", "Fresh Momentum Ignition", "Reclaim Continuation"}
    )
    high_confidence = readiness == "high_confidence_ready"
    matured_enough = age_sec >= min_age_sec and cycles >= min_cycles
    survival_ok = min_drift > max_adverse_drift and drift >= max_adverse_drift / 2.0
    quiet_absorption_continuation = (
        phase == "quiet_absorption_continuation"
        and seller_state in {"constructive", "strong"}
        and volume_state in {"quiet_absorption", "dormant_liquid", "constructive", "strong"}
        and pair_state in {"confirmed", "acceptable", "unknown"}
        and fake_state in {"very_low", "low", "moderate"}
        and cycles >= max(min_cycles, quiet_absorption_min_cycles)
        and drift >= quiet_absorption_ready_drift
        and min_drift > max_adverse_drift
    )
    recovery_ok = (
        previous_state == "DETERIORATED"
        and not deteriorated
        and cycles >= max(min_cycles, deteriorated_recovery_cycles)
        and drift >= deteriorated_recovery_drift
        and max_drift >= deteriorated_recovery_drift
        and seller_state in {"constructive", "strong"}
        and pair_state in {"confirmed", "acceptable", "unknown"}
        and fake_state in {"very_low", "low", "moderate"}
    )

    if deteriorated:
        state = "DETERIORATED"
        buy_allowed = False
        reason = "alert_deteriorated_after_detection"
    elif previous_state == "DETERIORATED" and not recovery_ok:
        state = "DETERIORATED"
        buy_allowed = False
        reason = "deteriorated_requires_structural_recovery"
    elif quiet_absorption_continuation:
        state = "BUY_READY"
        buy_allowed = True
        reason = "quiet_absorption_continuation_survived"
        readiness = "ready"
        phase = "quiet_absorption_continuation"
    elif high_confidence and high_confidence_immediate:
        state = "BUY_READY"
        buy_allowed = True
        reason = "high_confidence_control_shift"
    elif readiness in {"ready", "high_confidence_ready"} and matured_enough and survival_ok:
        state = "BUY_READY"
        buy_allowed = True
        reason = "alert_survived_and_matured" if previous_state != "DETERIORATED" else "deteriorated_recovered_structurally"
    elif readiness in {"ready", "high_confidence_ready", "watch"}:
        state = "MATURING" if cycles >= 2 else "WATCHING"
        buy_allowed = False
        reason = "waiting_for_maturity_confirmation"
    else:
        state = "WATCHING"
        buy_allowed = False
        reason = "setup_not_ready_after_detection"

    # Preserve lifecycle continuity without creating an entry bypass.  A soft
    # one-cycle loss of readiness no longer causes BUY_READY/MATURING chatter,
    # but the held state is explicitly non-executable until the raw profile is
    # BUY_READY again.  Deterioration is never delayed.
    raw_state = state
    raw_buy_allowed = buy_allowed
    raw_reason = reason
    soft_exit_cycles = int(alert.get("buy_ready_soft_exit_cycles", 0) or 0)
    hysteresis_hold = False
    if raw_state == "BUY_READY":
        soft_exit_cycles = 0
    elif (
        buy_ready_hysteresis_enabled
        and previous_state == "BUY_READY"
        and raw_state in {"MATURING", "WATCHING"}
        and not deteriorated
    ):
        soft_exit_cycles += 1
        last_confirmed_ready_ts = float(alert.get("last_buy_ready_ts", now) or now)
        since_confirmed_ready_sec = max(0.0, now - last_confirmed_ready_ts)
        confirm_cycles = max(1, int(buy_ready_soft_exit_confirm_cycles))
        grace_sec = max(0.0, float(buy_ready_soft_exit_grace_sec))
        if soft_exit_cycles < confirm_cycles or since_confirmed_ready_sec <= grace_sec:
            state = "BUY_READY"
            buy_allowed = False
            reason = "buy_ready_hysteresis_hold_requires_raw_reconfirmation"
            hysteresis_hold = True
    else:
        soft_exit_cycles = 0

    return {
        "alert_state": state,
        "buy_allowed": buy_allowed,
        "decision_reason": reason,
        "raw_alert_state": raw_state,
        "raw_buy_allowed": raw_buy_allowed,
        "raw_decision_reason": raw_reason,
        "buy_ready_hysteresis_hold": hysteresis_hold,
        "buy_ready_soft_exit_cycles": soft_exit_cycles,
        "cycles_seen": cycles,
        "age_sec": age_sec,
        "drift_from_first": drift,
        "min_drift_from_first": min_drift,
        "max_drift_from_first": max_drift,
        "entry_readiness": readiness,
        "detection_phase": phase,
        "fake_bounce_risk": fake_state,
        "pair_confirmation": pair_state,
        "seller_control": seller_state,
        "volume_quality": volume_state,
        "reclaim_quality": reclaim_state,
        "quiet_absorption_continuation": quiet_absorption_continuation,
        "recovery_ok": recovery_ok,
    }


# Alias explicit pentru a evita confuzia cu Movement Lifecycle Gate-ul de pre-buy.
evaluate_alert_maturity_state = evaluate_alert_lifecycle
