from typing import NamedTuple

from fastapi_canon.codegen.models import SdkModels
from fastapi_canon.codegen.openapi import problem_uri
from fastapi_canon.codegen.schema_emitter import property_name
from fastapi_canon.codegen.templating import template_environment


def problems_module(models: SdkModels) -> str:
    declared: dict[str, list[str]] = {}
    for raw, schema in sorted(models.schemas.items()):
        if not isinstance(schema, dict) or schema.get("x-canon-problem") is not True:
            continue
        code = schema.get("properties", {}).get("code", {})
        if isinstance(code, dict) and isinstance(code.get("const"), str):
            name = property_name(code["const"])
            declared.setdefault(name, []).append("M." + models.names[raw])
    env = template_environment("fastapi_canon.codegen", trim_blocks=True)
    problems = {code: " | ".join(types) for code, types in sorted(declared.items())}
    return env.get_template("app-problems.ts.j2").render(problems=problems)


class HttpProblem(NamedTuple):
    code: str
    status: int
    required: list[str]


def http_problem_types(models: SdkModels) -> dict[str, HttpProblem]:
    declared: dict[str, HttpProblem] = {}
    for schema in models.schemas.values():
        if not isinstance(schema, dict) or schema.get("x-canon-problem") is not True:
            continue
        properties = schema.get("properties", {})
        if not isinstance(properties, dict) or not all(
            isinstance(properties.get(key), dict) for key in ("type", "code", "status")
        ):
            continue
        uri = problem_uri(schema)
        code = properties.get("code", {}).get("const")
        status = properties.get("status", {}).get("const")
        if isinstance(uri, str) and isinstance(code, str) and isinstance(status, int):
            required = set(schema.get("required", ())) - {
                "code",
                "title",
                "type",
                "status",
            }
            declared[uri] = HttpProblem(code, status, sorted(required))
    return declared
