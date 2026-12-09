from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any

from pydantic import BaseModel

from ..observability.trace import span


class Permission(str, Enum):
    READ = "read"
    PROPOSE = "propose"
    EXECUTE = "execute"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    params_schema: type[BaseModel]
    permission: Permission
    func: Callable[[BaseModel], BaseModel]

    def json_schema(self) -> dict[str, Any]:
        schema = self.params_schema.model_json_schema()
        schema["title"] = self.name
        return schema


_REGISTRY: dict[str, ToolSpec] = {}


def register(spec: ToolSpec) -> ToolSpec:
    if spec.name in _REGISTRY:
        raise ValueError(f"tool already registered: {spec.name}")
    _REGISTRY[spec.name] = spec
    return spec


def get(name: str) -> ToolSpec:
    try:
        return _REGISTRY[name]
    except KeyError as exc:
        raise KeyError(f"unknown tool: {name}") from exc


def list_tools() -> list[ToolSpec]:
    return sorted(_REGISTRY.values(), key=lambda spec: spec.name)


def list_by_permission(permission: Permission | str) -> list[ToolSpec]:
    level = Permission(permission)
    return [spec for spec in list_tools() if spec.permission == level]


def invoke(name: str, payload: dict[str, Any]) -> BaseModel:
    spec = get(name)
    args = spec.params_schema.model_validate(payload)
    with span(name, tool=name, params=args.model_dump()):
        result = spec.func(args)
    if not isinstance(result, BaseModel):
        raise TypeError(f"{name} returned {type(result).__name__}, expected a Pydantic model")
    return result


def tool(
    *,
    name: str,
    description: str,
    permission: Permission,
    args_model: type[BaseModel],
    result_model: type[BaseModel] | None = None,
) -> Callable[[Callable[[BaseModel], BaseModel]], Callable[[BaseModel], BaseModel]]:
    def decorator(
        func: Callable[[BaseModel], BaseModel],
    ) -> Callable[[BaseModel], BaseModel]:
        register(
            ToolSpec(
                name=name,
                description=description,
                params_schema=args_model,
                permission=permission,
                func=func,
            )
        )
        return func

    return decorator


def get_tool(name: str) -> ToolSpec:
    return get(name)


def invoke_tool(name: str, payload: dict[str, Any]) -> BaseModel:
    return invoke(name, payload)
