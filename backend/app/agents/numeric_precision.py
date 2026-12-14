"""Shared exact Decimal serialization and derived-value rounding policy."""

from decimal import ROUND_HALF_EVEN, Decimal, localcontext

DERIVED_PRECISION = 28


def decimal_text(value: Decimal, *, derived: bool = False) -> str:
    """Canonical base-10 string; never exponential notation or negative zero."""
    if derived:
        with localcontext() as ctx:
            ctx.prec = DERIVED_PRECISION
            ctx.rounding = ROUND_HALF_EVEN
            value = +value
    if not value:
        return "0"
    result = format(value, "f")
    return result.rstrip("0").rstrip(".") if "." in result else result
