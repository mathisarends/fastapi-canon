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
    registry: ErrorCatalog,
) -> None:
    base = registry.type_base
    internal_type = (
        f"{base}/internal_error" if base else "urn:fastapi-canon:internal_error"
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
                "const": "internal_error",
            },
        },
    )
    name = "CanonInternalServerErrorEmbedded"
    add_problem_component(components, name, internal)
    problems: list[JsonValue] = [
        *profile["problems"],
        {"$ref": f"#/components/schemas/{name}"},
    ]
    for status, response in responses.items():
        media = response.get("content", {}).get("text/event-stream")
        if not str(status).startswith("2") or not isinstance(media, dict):
            continue
        business = copy.deepcopy(media.get("itemSchema"))
        if not isinstance(business, dict):
            raise ErrorConfigurationError(
                "Canon event streams require a typed SSE item schema"
            )
        if profile.get("resume"):
            business["required"] = ["data", "id"]
            business["properties"]["id"] = {"type": "string", "pattern": "^[!-~]+$"}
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
