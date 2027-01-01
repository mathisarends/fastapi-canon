# Reference service

This tasks API tests Canon as an installed package. CI and the release workflow
build both wheels and run these tests against them. To build your own app, start
with the [quickstart](../../docs/quickstart.md).

Run from the repository root:

```console
uv sync --frozen --all-groups
uv run --frozen --directory scripts/reference-service --project ../.. python -m pytest -q
uv run --locked python scripts/check_distributions.py
```
