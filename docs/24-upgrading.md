# 24. Upgrading

Keep the extras your project uses. Remove any `fastapi-canon` Git entry from
`[tool.uv.sources]`. For the quickstart, update both dependencies before resolving them.

```console
uv add --frozen --dev "fastapi-canon[codegen]~=0.56.0"
uv add "fastapi-canon[server]~=0.56.0"
```

Apply the **Breaking changes** in the [changelog](../CHANGELOG.md). Keep the
existing client manifests until generation finishes.

```console
uv run fastapi-canon check composition --app src.app:app
uv run fastapi-canon check errors src --fail-on warning --require-complete
uv run fastapi-canon generate
uv run fastapi-canon generate --check --diff
```

## Older versions

Compare [old and new code](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.53.0/docs/24-upgrading.md#update-an-application) for 0.46 to 0.53.
From 0.45 or earlier, first follow the
[0.46 upgrade guide](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.46.0/docs/24-upgrading.md).
Look up a migration code offline:

```console
fastapi-canon explain CANON-029-NATIVE-SSE-ROUTES
```
