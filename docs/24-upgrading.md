# 24. Upgrading

Apply the **Breaking changes** of each release in the [changelog](../CHANGELOG.md). Then
check the app and regenerate its clients:

```console
uv add "fastapi-canon @ git+https://github.com/mathisarends/fastapi-canon.git@main"
uv lock --upgrade-package fastapi-canon
fastapi-canon check composition --app app.main:app
fastapi-canon check errors src --fail-on warning --require-complete
fastapi-canon generate --check --diff
fastapi-canon generate
```

Keep old client manifests until the first generation finishes.

## Older versions

Compare [old and new code](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.53.0/docs/24-upgrading.md#update-an-application) for 0.46 to 0.53.
From 0.45 or earlier, first follow the
[0.46 upgrade guide](https://github.com/mathisarends/fastapi-canon/blob/fastapi-canon-v0.46.0/docs/24-upgrading.md).
Look up a migration code offline:

```console
fastapi-canon explain CANON-029-NATIVE-SSE-ROUTES
```
