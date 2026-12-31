from smelt.rules import forbid, imports

forbid(
    "project/settings-facade",
    imports.to_package(
        "fastapi_canon.integrations.settings.environment"
    ).excluding_package("fastapi_canon.integrations.settings"),
    hint="Import Settings from fastapi_canon.integrations.settings.",
)
