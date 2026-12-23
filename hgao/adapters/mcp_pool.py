from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Any, Callable


class ToolArgumentError(ValueError):
    """Tham số gọi tool không khớp JSON Schema đã khai báo."""


@dataclass
class ToolSpec:
    name: str
    summary: str
    json_schema: dict[str, Any]
    fn: Callable[..., Any]


_TYPE_CHECKS: dict[str, Callable[[Any], bool]] = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
    "null": lambda v: v is None,
}


def _validate_value(tool: str, path: str, value: Any, schema: dict[str, Any]) -> None:
    expected = schema.get("type")
    if expected is not None:
        types = [expected] if isinstance(expected, str) else list(expected)
        checkers = [_TYPE_CHECKS[t] for t in types if t in _TYPE_CHECKS]
        if checkers and not any(c(value) for c in checkers):
            raise ToolArgumentError(
                f"Tool '{tool}': argument '{path}' must be of type {expected}, got {type(value).__name__}"
            )
    if "enum" in schema and value not in schema["enum"]:
        raise ToolArgumentError(f"Tool '{tool}': argument '{path}'={value!r} is not in enum {schema['enum']!r}")
    if isinstance(value, dict) and ("properties" in schema or "required" in schema):
        _validate_object(tool, path, value, schema)
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for i, item in enumerate(value):
            _validate_value(tool, f"{path}[{i}]", item, schema["items"])


def _validate_object(tool: str, path: str, args: dict[str, Any], schema: dict[str, Any]) -> None:
    props: dict[str, Any] = schema.get("properties") or {}
    for req in schema.get("required") or []:
        if req not in args:
            raise ToolArgumentError(f"Tool '{tool}': missing required argument '{req}'")
    extra = [k for k in args if k not in props]
    addl = schema.get("additionalProperties", True)
    if extra and addl is False:
        raise ToolArgumentError(f"Tool '{tool}': unexpected argument(s): {sorted(extra)}")
    for key, val in args.items():
        sub = props.get(key)
        if sub is None and isinstance(addl, dict):
            sub = addl
        if sub is not None:
            _validate_value(tool, key if not path else f"{path}.{key}", val, sub)


def validate_tool_arguments(spec: ToolSpec, args: dict[str, Any]) -> None:
    """Validate kwargs theo `spec.json_schema` (object/properties/required/type/enum/additionalProperties)."""
    schema = spec.json_schema or {}
    _validate_object(spec.name, "", dict(args), schema)


class ProgressiveToolRegistry:
    """Progressive tool loading (học từ Pi/OpenCode để giảm fixed tokens nền).

    - `list_compact()`: chỉ trả tên + mô tả 1 dòng để inject vào system prompt.
    - `expand(names)`: chỉ nạp JSON schema đầy đủ cho đúng tool agent đang cần.
    - `call(name, **kwargs)` / `await acall(name, **kwargs)`: validate tham số theo
      JSON Schema trước khi gọi (v1.0.1 không validate).
    """

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec:
        if name not in self._tools:
            raise KeyError(f"Tool not registered: {name}")
        return self._tools[name]

    def list_compact(self) -> list[dict[str, str]]:
        return [
            {"name": spec.name, "summary": spec.summary}
            for spec in sorted(self._tools.values(), key=lambda s: s.name)
        ]

    def expand(self, names: list[str]) -> dict[str, dict[str, Any]]:
        expanded: dict[str, dict[str, Any]] = {}
        for name in names:
            spec = self.get(name)
            expanded[name] = {
                "name": spec.name,
                "summary": spec.summary,
                "schema": spec.json_schema,
            }
        return expanded

    def validate(self, name: str, **kwargs: Any) -> None:
        validate_tool_arguments(self.get(name), kwargs)

    def call(self, name: str, **kwargs: Any) -> Any:
        spec = self.get(name)
        validate_tool_arguments(spec, kwargs)
        return spec.fn(**kwargs)

    async def acall(self, name: str, **kwargs: Any) -> Any:
        spec = self.get(name)
        validate_tool_arguments(spec, kwargs)
        result = spec.fn(**kwargs)
        if inspect.isawaitable(result):
            return await result
        return result
