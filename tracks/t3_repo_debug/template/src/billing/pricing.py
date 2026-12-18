"""Deterministic price book and currency-specific unit price lookup."""

from __future__ import annotations

from decimal import Decimal

from ..common.errors import CurrencyError
from .models import PriceRule


_DEFAULT_RATES: tuple[PriceRule, ...] = (
    PriceRule(metric="api_calls", currency="USD", unit_price_minor=2, tier="standard"),
    PriceRule(metric="api_calls", currency="USD", unit_price_minor=1, tier="enterprise"),
    PriceRule(metric="api_calls", currency="EUR", unit_price_minor=2, tier="standard"),
    PriceRule(metric="api_calls", currency="GBP", unit_price_minor=2, tier="standard"),
    PriceRule(metric="api_calls", currency="JPY", unit_price_minor=3, tier="standard"),
    PriceRule(metric="api_calls", currency="KRW", unit_price_minor=35, tier="standard"),
    PriceRule(metric="api_calls", currency="BHD", unit_price_minor=8, tier="standard"),
    PriceRule(metric="api_calls", currency="KWD", unit_price_minor=6, tier="standard"),
    PriceRule(metric="storage_mb", currency="USD", unit_price_minor=5, tier="standard"),
    PriceRule(metric="storage_mb", currency="EUR", unit_price_minor=5, tier="standard"),
    PriceRule(metric="storage_mb", currency="JPY", unit_price_minor=8, tier="standard"),
    PriceRule(metric="compute_min", currency="USD", unit_price_minor=10, tier="standard"),
    PriceRule(metric="compute_min", currency="BHD", unit_price_minor=38, tier="standard"),
    PriceRule(
        metric="compute_min",
        currency="USD",
        unit_price_minor=8,
        tier="enterprise",
        included_quantity=Decimal("10"),
    ),
)


class PriceBook:
    """In-memory catalog resolving (metric, currency, tier) to a PriceRule."""

    def __init__(self, rules: tuple[PriceRule, ...] | None = None) -> None:
        self._rules: dict[tuple[str, str, str], PriceRule] = {}
        for rule in rules if rules is not None else _DEFAULT_RATES:
            self.register(rule)

    def register(self, rule: PriceRule) -> None:
        key = (rule.metric.strip().lower(), rule.currency.strip().upper(), rule.tier.strip().lower())
        self._rules[key] = rule

    def resolve(self, metric: str, currency: str, tier: str = "standard") -> PriceRule:
        m = metric.strip().lower()
        c = currency.strip().upper()
        t = tier.strip().lower()
        if (m, c, t) in self._rules:
            return self._rules[(m, c, t)]
        if (m, c, "standard") in self._rules:
            return self._rules[(m, c, "standard")]
        raise CurrencyError(f"No price rule configured for metric={m!r}, currency={c!r}, tier={t!r}")
