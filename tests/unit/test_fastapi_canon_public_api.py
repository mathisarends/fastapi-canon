from importlib import import_module

import pytest


@pytest.mark.parametrize(
    ("namespace", "removed"),
    [
        (
            "error",
            (
                "Error",
                "ErrorConfigurationError",
                "ErrorRegistry",
                "registry_scope",
                "resolved_registry",
            ),
        ),
        ("contracts", ("OPENAPI", "route_exporters", "export_contracts")),
    ],
)
def test_implementation_details_are_not_reexported(
    namespace: str, removed: tuple[str, ...]
) -> None:
    module = import_module(f"fastapi_canon.{namespace}")
    assert [name for name in removed if hasattr(module, name)] == []
