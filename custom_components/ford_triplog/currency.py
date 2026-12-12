"""Currency codes used in Triplog cost settings."""

import re

EUROPEAN_CURRENCIES = (
    "ALL", "AMD", "AZN", "BAM", "BYN", "CHF", "CZK", "DKK",
    "EUR", "GBP", "GEL", "GGP", "GIP", "HUF", "IMP", "ISK",
    "JEP", "KZT", "MDL", "MKD", "NOK", "PLN", "RON", "RSD",
    "RUB", "SEK", "TRY", "UAH",
)

CONF_DEFAULT_CURRENCY = "default_currency"


def is_currency_code(value: str) -> bool:
    """Check the syntax of a stored currency code."""
    return isinstance(value, str) and re.fullmatch(r"[A-Z]{3}", value) is not None
