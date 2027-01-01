from typing import NamedTuple, get_args

from fastapi_canon.codegen.errors import UnsupportedContractError
from fastapi_canon.codegen.identifiers import typescript_identifier
from fastapi_canon.codegen.models import SdkModels
from fastapi_canon.codegen.openapi import enum_members, problem_uri
from fastapi_canon.codegen.schema_emitter import property_name
from fastapi_canon.codegen.templating import template_environment
from fastapi_canon.error.issues import IssueCode


class ProblemVariant(NamedTuple):
    model: str
    code: str
    uri: str
    status: int | None
    required: list[str]


class HttpProblem(NamedTuple):
    code: str
    status: int
    required: list[str]


def problem_files(
    models: SdkModels, *, operations: bool, inputs: bool
) -> dict[str, str]:
    variants = _variants(models)
    declared: dict[str, list[str]] = {}
    http = {}
    for raw, variant in variants.items():
        name = property_name(variant.code)
        declared.setdefault(name, []).append("M." + variant.model)
        if variant.status is not None:
            uri = problem_uri(models.schemas[raw])
            assert uri is not None
            http[uri] = HttpProblem(variant.code, variant.status, variant.required)
    problems = {code: " | ".join(types) for code, types in sorted(declared.items())}
    env = template_environment("fastapi_canon.codegen", trim_blocks=True)
    env.filters["identifier"] = typescript_identifier
    return {
        "src/problems.ts": env.get_template("app-problems.ts.j2").render(
            problems=problems,
            variants=variants.values(),
            operations=operations,
            inputs=inputs,
        ),
        "src/transport/problem.ts": env.get_template("problem.ts.j2").render(
            http_problems=http,
            issue_codes=enum_members(set(get_args(IssueCode.__value__))),
        ),
    }


def _variants(models: SdkModels) -> dict[str, ProblemVariant]:
    variants = {}
    for raw, schema in sorted(models.schemas.items()):
        if not isinstance(schema, dict) or schema.get("x-canon-problem") is not True:
            continue
        properties = schema.get("properties", {})
        match properties:
            case {"code": {"const": str(code)}, "type": {"const": str(uri)}}:
                pass
            case {"code": {"const": str()}}:
                raise UnsupportedContractError(f"Missing problem type URI for {raw}")
            case _:
                continue
        status = properties.get("status", {}).get("const")
        if "status" in properties and type(status) is not int:
            raise UnsupportedContractError(f"Missing problem status for {raw}")
        required = set(schema.get("required", ())) - {"code", "title", "type", "status"}
        variants[raw] = ProblemVariant(
            models.names[raw], code, uri, status, sorted(required)
        )
    return variants
