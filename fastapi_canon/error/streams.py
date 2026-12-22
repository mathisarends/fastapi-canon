import copy
from typing import Any

from fastapi_canon.errors import ErrorConfigurationError

from .contracts import ErrorCatalog
from .schemas import add_problem_component, problem_document
from .types import CODE_PATTERN, ControlEventSchema, JsonValue


def compile_stream_contract(
    profile: dict[str, Any],
    responses: dict[str, Any],
    components: dict[str, Any],
    *,
    registry: ErrorCatalog | None,
) -> None:
    base = registry.type_base if registry is not None else None
    internal_type = (
        f"{base}/internal_server_error"
        if base
        else "urn:fastapi-canon:internal_server_error"
    )
    internal = problem_document(
        "Problem",
        {
            "type": {
                "type": "string",
                "format": "uri-reference",
                "const": internal_type,
            },
            "title": {"type": "string"},
            "code": {
                "type": "string",
                "pattern": CODE_PATTERN.pattern,
                "const": "internal_server_error",
            },
        },
    )
    name = "CanonInternalServerErrorEmbedded"
    add_problem_component(components, name, internal)
    problems = [*profile["problems"], {"$ref": f"#/components/schemas/{name}"}]
    for status, response in responses.items():
        media = response.get("content", {}).get("text/event-stream")
        if not str(status).startswith("2") or not isinstance(media, dict):
            continue
        business = copy.deepcopy(media.get("itemSchema"))
        if not isinstance(business, dict):
            raise ErrorConfigurationError(
                "Canon streams require a typed SSE item schema"
            )
        profile["businessItemSchema"] = copy.deepcopy(business)
        business.setdefault("properties", {}).setdefault("event", {}).update(
            {"not": {"pattern": "^canon\\."}}
        )
        media["itemSchema"] = {
            "oneOf": [
                business,
                _control_event("canon.problem", {"anyOf": problems}),
                _control_event(
                    "canon.complete", {"type": "object", "maxProperties": 0}
                ),
            ]
        }


def _control_event(event: str, data: dict[str, JsonValue]) -> ControlEventSchema:
    return {
        "type": "object",
        "properties": {
            "event": {"type": "string", "const": event},
            "data": {
                "type": "string",
                "contentMediaType": "application/json",
                "contentSchema": data,
            },
        },
        "required": ["event", "data"],
    }
