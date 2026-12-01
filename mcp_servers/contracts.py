"""Publish and enforce cross-field input rules through the same JSON Schema."""
from functools import wraps
from inspect import signature

from fastmcp.tools.tool import Tool
from jsonschema import Draft202012Validator

from .errors import tool_error


def contract_tool(server, *, conditions, **options):
    def decorate(fn):
        validator = Draft202012Validator({"allOf": conditions})
        parameters = signature(fn)

        @wraps(fn)
        async def call(*args, **kwargs):
            values = parameters.bind(*args, **kwargs)
            values.apply_defaults()
            error = next(validator.iter_errors(values.arguments), None)
            if error:
                missing = ([key for key in error.validator_value if key not in error.instance]
                    if error.validator == "required" and isinstance(error.instance, dict) else [])
                message = "缺少必需参数："+"、".join(missing) if missing else "参数不符合当前检索方式的要求"
                return tool_error("invalid_parameters", message,
                    validation={"path": list(error.absolute_path), "message": message})
            return await fn(*args, **kwargs)

        tool = Tool.from_function(call, **options)
        tool.parameters["allOf"] = conditions
        server.add_tool(tool)
        return fn
    return decorate
