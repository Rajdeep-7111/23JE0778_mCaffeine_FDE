"""Jinja setup shared by the pages and the error handler."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates

from .auth import csrf_token
from .values import money_input, quantity_input, show_date, show_money

HERE = Path(__file__).parent
STATIC_DIR = HERE / "static"
templates = Jinja2Templates(directory=HERE / "templates")

IST = timezone(timedelta(hours=5, minutes=30))


def show_time(value: datetime | None) -> str:
    """DB server time, shown in IST. SQLite returns naive UTC, Postgres returns aware datetimes."""
    if value is None:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(IST).strftime("%d-%m-%Y %H:%M IST")


templates.env.globals.update(
    money=show_money, date=show_date, when=show_time, money_input=money_input, qty_input=quantity_input,
)


def flash(request: Request, message: str, kind: str = "ok") -> None:
    request.session.setdefault("flash", []).append([kind, message])


def render(request: Request, name: str, context: dict | None = None, status_code: int = 200):
    ctx = dict(context or {})
    ctx.setdefault("user", None)
    ctx["csrf"] = csrf_token(request)
    ctx["flashes"] = request.session.pop("flash", [])
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)
