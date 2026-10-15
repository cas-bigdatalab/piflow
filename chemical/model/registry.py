"""Decorator-based registry for IDAES-backed operators."""
from __future__ import annotations
from typing import TypeVar
from .operator_base import IDAESOperator

OperatorClass = TypeVar("OperatorClass", bound=type[IDAESOperator])
OPERATOR_REGISTRY: dict[str, type[IDAESOperator]] = {}

def register_operator(operator_class: OperatorClass) -> OperatorClass:
    name = operator_class.operator_type
    if not name or name == "IDAESOperator":
        raise ValueError("operator class must define a concrete operator_type")
    if name in OPERATOR_REGISTRY:
        raise ValueError(f"duplicate operator type: {name!r}")
    OPERATOR_REGISTRY[name] = operator_class
    return operator_class

def get_operator_class(operator_type: str) -> type[IDAESOperator]:
    try:
        return OPERATOR_REGISTRY[operator_type]
    except KeyError as exc:
        raise ValueError(f"unknown chemical operator type: {operator_type!r}") from exc
