from smelt.rules import forbid, imports

forbid(
    "project/settings-facade",
    imports.to_package("fastapi_canon.integrations.environment").excluding_package(
        "fastapi_canon.integrations"
    ),
    hint="Import Settings from fastapi_canon.integrations.",
)
