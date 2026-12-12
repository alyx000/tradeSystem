"""仅处理事前披露且给定登记、除权与实际入账日的确定性权益。"""

from __future__ import annotations

from datetime import date

from pydantic import Field, model_validator

from ..config import Strict
from ..data.calendar import local, stamp
from .rules import lot


class Action(Strict):
    code: str
    record_day: str
    ex_day: str
    pay_day: str
    listing_day: str
    multiplier: float = Field(ge=1, le=100, strict=True)
    cash_per_share: float = Field(ge=0, le=1000, strict=True)
    known_at: str
    source: str = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def valid(self):
        lot(self.code)
        days = (self.record_day, self.ex_day, self.pay_day, self.listing_day)
        if (
            any(date.fromisoformat(d).isoformat() != d for d in days)
            or not self.record_day < self.ex_day <= min(self.pay_day, self.listing_day)
            or stamp(self.known_at) > local(self.ex_day, "09:15")
            or not self.source.strip()
            or not self.cash_per_share
            and self.multiplier == 1
        ):
            raise ValueError("权益披露、登记、除权或到账信息不足")
        return self


def validate_actions(actions, market):
    mapping = {}
    for event in actions:
        key = (event.code, event.ex_day)
        if key in mapping:
            raise ValueError("权益事件重复")
        if event.ex_day in market.days:
            if market.shift(event.ex_day, -1) != event.record_day:
                raise ValueError("登记日并非严格前一开放日")
            if any(
                d <= market.end and d not in market.days
                for d in (event.pay_day, event.listing_day)
            ):
                raise ValueError("权益入账或上市日不在开放日历")
            mapping[key] = event
    return mapping
