"""HTTP endpoint for the operators currently registered by the chemical model."""
from __future__ import annotations

from copy import deepcopy

from fastapi import APIRouter, Depends

from security.auth_dependency import get_current_user

from ..model import OPERATOR_REGISTRY


router = APIRouter(
    prefix="/chemical/process-simulations",
    tags=["Chemical Process Simulation"],
)


def list_available_operators() -> list[dict]:
    """Return editor metadata derived from the executable operator registry."""
    operators = []
    for operator_type, operator_class in sorted(OPERATOR_REGISTRY.items()):
        model_options = deepcopy(operator_class.model_option_schema())
        try:
            operator = operator_class(
                operator_id="operator_catalog_entry",
                property_package_id="property_package",
                model_options=model_options,
            )
            ports = operator.port_schema()
            specifications = operator.specification_schema()
        except (TypeError, ValueError):
            # A registry class that cannot expose its default schema should not
            # be advertised as available to the editor.
            continue

        operators.append({
            "type": operator_type,
            "native_idaes_class": operator_class.native_class_name,
            "ports": {
                name: {
                    "direction": port.direction.value,
                    "variables": dict(port.variables),
                }
                for name, port in ports.items()
            },
            "model_options": model_options,
            "specifications": specifications,
            "initialize_with_idaes": operator_class.initialize_with_idaes,
        })
    return operators


@router.get("/operators")
async def get_available_operators(current_user=Depends(get_current_user)):
    items = list_available_operators()
    return {"items": items, "total": len(items)}


__all__ = ["list_available_operators", "router"]
