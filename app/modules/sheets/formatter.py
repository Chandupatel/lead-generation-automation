"""
app/modules/sheets/formatter.py
Utility functions for formatting data before writing to Google Sheets.
Ensures consistent, human-readable output in all tabs.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, List, Optional


def fmt_date(dt: Optional[datetime], fmt: str = "%Y-%m-%d") -> str:
    return dt.strftime(fmt) if dt else ""


def fmt_datetime(dt: Optional[datetime]) -> str:
    return dt.strftime("%Y-%m-%d %H:%M UTC") if dt else ""


def fmt_list(items: Optional[List[str]], sep: str = ", ") -> str:
    if not items:
        return ""
    return sep.join(str(i) for i in items if i)


def fmt_pct(numerator: int, denominator: int, decimals: int = 1) -> str:
    if not denominator:
        return "0.0%"
    return f"{round(numerator / denominator * 100, decimals)}%"


def fmt_bool(value: bool) -> str:
    return "Yes" if value else "No"


def fmt_status(status: str) -> str:
    """Convert snake_case status to Title Case for display."""
    return status.replace("_", " ").title() if status else ""


def truncate(text: str, max_len: int = 100) -> str:
    if not text:
        return ""
    return text[:max_len] + "..." if len(text) > max_len else text


def make_hyperlink(url: str, label: str = "") -> str:
    """Create a Google Sheets hyperlink formula."""
    if not url:
        return ""
    display = label or url
    return f'=HYPERLINK("{url}","{display}")'


def header_row(fields: List[str]) -> List[str]:
    """Return header row formatted for Google Sheets (bold-ish with emoji prefix)."""
    return fields  # Sheets formatting is applied server-side via the API


def build_summary_row(stats: dict) -> List[Any]:
    """Build a summary stats row for the Campaign Stats tab."""
    sent = stats.get("sent", 0)
    opened = stats.get("opened", 0)
    replied = stats.get("replied", 0)
    meetings = stats.get("meetings", 0)
    bounced = stats.get("bounced", 0)
    unsubs = stats.get("unsubscribed", 0)

    def pct(n, d):
        return round(n / d * 100, 1) if d else 0.0

    return [
        stats.get("date", ""),
        sent,
        opened,
        replied,
        stats.get("interested", 0),
        stats.get("not_interested", 0),
        meetings,
        bounced,
        unsubs,
        pct(opened, sent),
        pct(replied, sent),
        pct(meetings, sent),
    ]
