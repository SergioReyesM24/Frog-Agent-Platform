"""Types for Kubernetes 34.x quantity helpers, which ship without py.typed."""

# Check the overlay against the installed SDK with:
# .venv/Scripts/python.exe -m mypy.stubtest --mypy-config-file mypy.ini kubernetes.utils.quantity
from decimal import Decimal

def parse_quantity(quantity: str | float | Decimal) -> Decimal: ...
def format_quantity(quantity_value: Decimal, suffix: str, quantize: Decimal | None = ...) -> str: ...
