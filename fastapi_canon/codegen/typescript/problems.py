from fastapi_canon.codegen.models import SdkModels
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
