from datetime import date, timedelta

from fastapi import HTTPException

from app.models import Clinic
from app.services.clinic import clinic_now

RANGES = {"today": "Today", "yesterday": "Yesterday", "7d": "Last 7 days", "30d": "Last 30 days", "month": "This month",
          "last_month": "Last month", "year": "This year", "custom": "Custom range"}


def resolve_range(clinic: Clinic, rng: str = "30d", start: date | None = None, end: date | None = None) -> tuple[date, date, str]:
    today = clinic_now(clinic).date()
    if rng == "today":
        s = e = today
    elif rng == "yesterday":
        s = e = today - timedelta(days=1)
    elif rng == "7d":
        s, e = today - timedelta(days=6), today
    elif rng == "30d":
        s, e = today - timedelta(days=29), today
    elif rng == "month":
        s, e = today.replace(day=1), today
    elif rng == "last_month":
        e = today.replace(day=1) - timedelta(days=1)
        s = e.replace(day=1)
    elif rng == "year":
        s, e = today.replace(month=1, day=1), today
    elif rng == "custom":
        if not start or not end:
            raise HTTPException(422, "Choose both a start and an end date for a custom range.")
        s, e = start, end
    else:
        raise HTTPException(422, f"Unknown range '{rng}'. Use one of: {', '.join(RANGES)}")
    if e < s:
        raise HTTPException(422, "The end date must be on or after the start date.")
    if (e - s).days > 366 * 2:
        raise HTTPException(422, "Date ranges are limited to two years.")
    label = RANGES[rng] if rng != "custom" else f"{s:%d %b %Y} – {e:%d %b %Y}"
    return s, e, label


def days_between(s: date, e: date) -> list[date]:
    return [s + timedelta(days=i) for i in range((e - s).days + 1)]
