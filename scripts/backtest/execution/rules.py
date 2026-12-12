"""仅限有逐日限价的境内人民币普通股。金额以元、数量以股计。"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Context, Decimal, localcontext


def money(x) -> float:
    with localcontext(Context(prec=34)):
        return float(Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def lot(code: str) -> tuple[int, int, str]:
    if re.fullmatch(r"68[89]\d{3}\.SH", code):
        return 200, 1, "KSH"
    if re.fullmatch(r"(?:[48]\d{5}|920\d{3})\.BJ", code):
        return 100, 1, "BJS"
    if re.fullmatch(r"(?:60\d{4}\.SH|(?:00|30)\d{4}\.SZ)", code):
        return 100, 100, "GEM" if code.startswith("30") else "MainBoard"
    raise ValueError(f"未支持证券类别 {code}")


def units(code: str, quantity: float) -> int:
    minimum, step, _ = lot(code)
    return int(quantity // step) * step if quantity >= minimum else 0


@dataclass(frozen=True)
class Fees:
    commission_bps: float = 3
    minimum: float = 5

    def __post_init__(self):
        if not 0 <= self.commission_bps <= 100 or not 0 <= self.minimum <= 1000:
            raise ValueError("手续费设定无效")

    def calculate(
        self, day: str, side: str, notional: float
    ) -> tuple[float, float, float]:
        if (
            date.fromisoformat(day) < date(2023, 1, 1)
            or side not in ("buy", "sell")
            or notional <= 0
        ):
            raise ValueError("仅支持 2023 年起的 A 股买卖")
        with localcontext(Context(prec=34)):
            value = Decimal(str(money(notional)))
            stamp = Decimal("0.001" if day < "2023-08-28" else "0.0005")
            return (
                money(
                    max(
                        Decimal(str(self.minimum)),
                        value * Decimal(str(self.commission_bps)) / 10000,
                    )
                ),
                money(value * stamp) if side == "sell" else 0.0,
                money(value * Decimal("0.00001")),
            )


@dataclass(frozen=True)
class Quote:
    code: str
    price: float
    volume: int
    down: float
    up: float

    def __post_init__(self):
        lot(self.code)
        if not (
            math.isfinite(self.up)
            and 0 < self.down < self.up
            and self.down <= self.price <= self.up
            and isinstance(self.volume, int)
            and self.volume >= 0
        ):
            raise ValueError("无效撮合价格、成交量或历史限价")


@dataclass(frozen=True)
class Fill:
    filled: int = 0
    price: float | None = None
    commission: float = 0
    tax: float = 0
    transfer: float = 0
    reason: str = ""

    @property
    def cost(self) -> float:
        return money(self.commission + self.tax + self.transfer)
