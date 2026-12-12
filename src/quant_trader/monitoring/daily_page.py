"""Read-only notification dashboard."""
from .html import page
from quant_trader.notifications.daily_digest import render_section


def render():
    return page("每日通知", render_section(), refresh=30)
