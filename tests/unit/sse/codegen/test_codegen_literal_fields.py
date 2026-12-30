import pytest
from pydantic import ValidationError

from fastapi_canon.sse.codegen import generate_python, generate_typescript
from tests.unit.sse.codegen.helpers import (
    compile_typescript,
    load_models,
    schema_contract,
    schema_document,
)


def test_single_constant_fields_remain_literals_and_preserve_python_defaults(tmp_path):
    contract = schema_contract(
        {"$ref": "#/components/schemas/DomainProblem"},
        {
            "DomainProblem": {
                "type": "object",
                "properties": {
                    "title": {"const": "Not found", "default": "Not found"},
                    "type": {"const": "urn:example:not_found"},
                    "decision": {"enum": ["approve", "reject"]},
                    "named": {"$ref": "#/components/schemas/SingleChoice"},
                },
                "required": ["type", "decision", "named"],
            },
            "SingleChoice": {"type": "string", "enum": ["only"]},
        },
    )
    typescript = generate_typescript(contract)["types.ts"]
    assert 'title?: "Not found";' in typescript
    assert 'type: "urn:example:not_found";' in typescript
    assert "DomainProblemTitle" not in typescript
    assert "DomainProblemType" not in typescript
    assert "export const DomainProblemDecision" in typescript
    assert "export const SingleChoice" in typescript
    with load_models(tmp_path, generate_python(contract)) as models:
        problem = models.DomainProblem(
            type="urn:example:not_found", decision="approve", named="only"
        )
        assert type(problem.title) is str
        assert problem.title == "Not found"
        assert problem.model_dump(exclude_unset=True)["title"] == "Not found"
        assert problem.decision is models.DomainProblemDecision.APPROVE
        assert problem.named is models.SingleChoice.ONLY
        assert not hasattr(models, "DomainProblemTitle")
        with pytest.raises(ValidationError):
            models.DomainProblem(
                type="urn:example:not_found",
                decision="approve",
                named="only",
                title=None,
            )


def test_readable_typescript_preserves_union_intersection_precedence(tmp_path):
    document = schema_document(
        {
            "allOf": [
                {"anyOf": [{"type": "string"}, {"type": "integer"}]},
                {"type": "string"},
            ],
        }
    )
    result = compile_typescript(
        tmp_path,
        document,
        'import type { ApiClient } from "./index.js";\n'
        'type Event = ReturnType<ApiClient["events"]> '
        "extends AsyncIterable<infer E> ? E : never;\n"
        'export const valid: Event = "text";\n'
        "// @ts-expect-error: number is excluded by the intersection\n"
        "export const invalid: Event = 42;\n",
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_stream_transport_renders_the_sdk_field_and_stream_hooks():
    contract = schema_contract(
        {
            "type": "object",
            "properties": {"event_id": {"type": "integer"}},
            "required": ["event_id"],
        }
    )
    python = generate_python(contract)
    assert "open_stream: OpenStream | None" in python["client.py"]
    typescript = generate_typescript(contract)
    assert "eventId: number" in typescript["_root/api.ts"]
    assert 'decodeFields("event", "events", value)' in typescript["_root/api.ts"]
