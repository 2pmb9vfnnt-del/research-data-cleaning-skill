"""Static regression cases for bounded quantity and unit labels.

These are synthetic interface checks, not formal case results.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import numericgate


def dimensionless(quantity, printed, value, blocks):
    return numericgate.validate_numeric(
        {"value": value, "as_printed": printed,
         "unit_status": "dimensionless", "quantity": quantity},
        blocks,
    )


def unit_item(unit, printed, value, blocks):
    return numericgate.validate_numeric(
        {"value": value, "as_printed": printed,
         "unit_status": "unit", "unit": unit},
        blocks,
    )


# F10 must not satisfy the F1 label, while exact F1 does.
assert dimensionless("F1", "0.921", "0.921", ["F10 0.921"])
assert not dimensionless("F1", "0.921", "0.921", ["F1 0.921"])

# Top-10 and Top-1.5 must not satisfy Top-1.
assert dimensionless("Top-1", "81.2%", "81.2", ["Top-10 81.2%"])
assert dimensionless("Top-1", "81.2%", "81.2", ["Top-1.5 81.2%"])
assert not dimensionless("Top-1", "81.2%", "81.2", ["Top-1 81.2%"])

# Unit adjacency still works when no space is printed.
assert not unit_item("ms", "128", "128", ["128ms"])
assert unit_item("m", "128", "128", ["128ms"])
assert unit_item("ms", "128", "128", ["128 s"])
assert not unit_item("ms", "128", "128", ["128 ms"])

# Printed precision and suffix remain strict.
assert dimensionless("Accuracy", "92.40%", "92.4", ["Accuracy 92.40%"])
assert dimensionless("Accuracy", "81.2%", "81.2", ["Accuracy 81.2‰"])
