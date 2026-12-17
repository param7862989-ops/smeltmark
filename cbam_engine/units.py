"""Quantities with units. Any conversion not listed here is an error, never a guess."""

from dataclasses import dataclass
from decimal import Decimal


class UnitError(ValueError):
    pass


# (from_unit, to_unit) -> multiply by this factor
_FACTORS = {
    ("kg", "t"): Decimal("0.001"),
    ("L", "kL"): Decimal("0.001"),
    ("kWh", "MWh"): Decimal("0.001"),
    ("GJ", "TJ"): Decimal("0.001"),
    ("MJ", "TJ"): Decimal("0.000001"),
    ("GJ/t", "TJ/t"): Decimal("0.001"),
    ("tCO2/GJ", "tCO2/TJ"): Decimal(1000),
    ("kgCO2/kWh", "tCO2/MWh"): Decimal(1),
    ("kgCO2/MWh", "tCO2/MWh"): Decimal("0.001"),
}


@dataclass(frozen=True)
class Quantity:
    value: Decimal
    unit: str

    def __post_init__(self):
        if not isinstance(self.value, Decimal):
            raise TypeError(f"Quantity value must be Decimal, got {type(self.value).__name__}")
        if not self.value.is_finite():
            raise ValueError(f"Quantity value must be finite, got {self.value}")

    def to(self, unit: str) -> "Quantity":
        if unit == self.unit:
            return self
        try:
            return Quantity(self.value * _FACTORS[(self.unit, unit)], unit)
        except KeyError:
            raise UnitError(f"cannot convert {self.unit} to {unit}") from None


def q(value: str | int | Decimal, unit: str) -> Quantity:
    """Shorthand. Strings, not floats, so values stay exact."""
    if isinstance(value, float):
        raise TypeError("use a string or Decimal, not float")
    return Quantity(Decimal(value), unit)
