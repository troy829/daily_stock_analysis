"""Timing for the fork's Friday report; unrelated to daily/manual analysis."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from src.core.trading_calendar import (
    MARKET_TIMEZONE,
    MarketPhase,
    build_market_phase_context,
    get_market_now,
    get_trading_dates,
)

TAIPEI = ZoneInfo("Asia/Taipei")


def weekly_report_cutoff(now: datetime) -> datetime | None:
    """Allow this week's Friday occurrence through Sunday, never a backfill."""
    if now.tzinfo is None:
        raise ValueError("Weekly report time must include a timezone")
    local = now.astimezone(TAIPEI)
    if local.weekday() < 4:
        return None
    friday = local - timedelta(days=local.weekday() - 4)
    cutoff = friday.replace(hour=18, minute=17, second=0, microsecond=0)
    return cutoff if local >= cutoff else None


def weekly_market_dates(cutoff: datetime) -> dict[str, date]:
    """Find a verified completed session in the report week for each market."""
    start = cutoff.date() - timedelta(days=cutoff.weekday())
    result = {}
    for market in MARKET_TIMEZONE:
        local_date = get_market_now(market, current_time=cutoff).date()
        sessions = get_trading_dates(market, start, local_date)
        if sessions is None or sessions.empty:
            continue
        phase = build_market_phase_context(market=market, current_time=cutoff)
        if phase.phase == MarketPhase.UNKNOWN:
            continue
        effective_date = phase.effective_daily_bar_date
        if any(session.date() == effective_date for session in sessions):
            result[market] = effective_date
    return result


def weekly_review_dates(
    session_dates: dict[str, date], now: datetime
) -> dict[str, date]:
    """Don't present a newer live index snapshot as the scheduled session."""
    result = {}
    for market, target in session_dates.items():
        current = build_market_phase_context(market=market, current_time=now)
        if current.phase == MarketPhase.UNKNOWN:
            continue
        if current.effective_daily_bar_date != target:
            continue
        if current.session_date > target and current.phase != MarketPhase.NON_TRADING:
            continue
        result[market] = target
    return result
