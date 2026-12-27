"""Shared template validation without the strategy publication and order services."""

from decimal import Decimal

from ..errors import APIError
from ..strategy.spec import TemplateSpec
from ..strategy.templates import CATALOG
from .catalogue import PAIRS, QUANTITY_STEP

SYMBOLS = tuple(s for s, pair in PAIRS.items() if pair.category == "crypto")
SCAN_LIMIT = 24
PARAM_LIMITS = {
    name: {
        key: {
            **param,
            **({"minimum": float(QUANTITY_STEP), "maximum": 999_999_999} if key == "quantity" else {}),
            **({"maximum": 60} if param["type"] == "integer" else {}),
        }
        for key, param in definition.params_schema["properties"].items()
    } for name, definition in CATALOG.items()
}


def validate(intent: dict) -> TemplateSpec:
    # Only the built-in interpreter is allowed here. Never accept source or a
    # polymorphic spec from a venue client.
    try:
        spec = TemplateSpec(kind="template", symbol=intent["symbol"], template=intent["template"],
                            params=intent["params"])
    except ValueError:
        raise APIError("invalid_strategy", "Check the template and its parameters") from None
    limits = PARAM_LIMITS[spec.template]
    if (spec.symbol not in SYMBOLS or Decimal(intent["budget"]) < 10
            or any(value > limits[key]["maximum"] for key, value in spec.params.items())
            or Decimal(str(spec.params["quantity"])) % QUANTITY_STEP):
        raise APIError("invalid_strategy", "Check the symbol, parameters, lot size and budget")
    return spec
