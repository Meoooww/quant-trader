"""Runtime validation shared by configuration, market data and trading records."""

from decimal import Decimal, InvalidOperation


def reject_if(invalid, message):
    if invalid:
        raise ValueError(message)


def dec(value):
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid decimal: {value!r}") from exc
    reject_if(not result.is_finite(), "Expected a finite decimal")
    return result


def number(value):
    """Plain decimal notation for orders and journals."""
    return format(dec(value).normalize(), "f")


def positive(value):
    value = dec(value)
    reject_if(value <= 0, "Expected a positive quantity or price")
    return value
