import pytest

from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.mcp import Mcp


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "relative",
        "/mcp?x=1",
        "/mcp#fragment",
        "/mcp path",
        "/../mcp",
        "//mcp",
        "/mcp\\other",
    ],
)
def test_invalid_endpoint_path(path: str) -> None:
    with pytest.raises(FeatureConfigurationError, match="path"):
        Mcp(path=path)


def test_endpoint_defaults() -> None:
    options = Mcp()
    assert options.path == "/mcp"
    assert options.name is None


def test_endpoint_path_is_normalized() -> None:
    assert Mcp(path="/agent/").path == "/agent"


@pytest.mark.parametrize(
    ("parameter", "value"),
    [("name", ""), ("instructions", "   "), ("version", 1), ("website_url", "")],
)
def test_server_texts_reject_other_values(parameter: str, value: object) -> None:
    with pytest.raises(FeatureConfigurationError, match=parameter):
        Mcp(**{parameter: value})  # type: ignore[arg-type]  # Invalid option value under test.


def test_icons_reject_other_objects() -> None:
    with pytest.raises(FeatureConfigurationError, match="icons"):
        Mcp(icons=("https://example.com/icon.png",))  # type: ignore[arg-type]  # Invalid option value under test.


@pytest.mark.parametrize("parameter", ["auth_factory", "middleware_factory"])
def test_async_runtime_factories_are_rejected(parameter: str) -> None:
    async def factory(container: object) -> None:
        return None

    with pytest.raises(FeatureConfigurationError, match="synchronous callable"):
        Mcp(**{parameter: factory})  # type: ignore[arg-type]  # Async factories are deliberately invalid.


@pytest.mark.parametrize("parameter", ["stateless_http", "mask_error_details"])
def test_runtime_flags_reject_non_booleans(parameter: str) -> None:
    with pytest.raises(FeatureConfigurationError, match=parameter):
        Mcp(**{parameter: "true"})  # type: ignore[arg-type]  # Invalid option value under test.


def test_request_state_security_rejects_a_bare_key() -> None:
    with pytest.raises(FeatureConfigurationError, match="request_state_security"):
        Mcp(request_state_security="k" * 32)  # type: ignore[arg-type]  # Invalid option value under test.


@pytest.mark.parametrize(
    ("ttl", "scope"),
    [(0, None), (True, None), (60, "shared"), (None, "private")],
)
def test_invalid_cache_hints(ttl: object, scope: object) -> None:
    field = "cache_scope" if scope == "shared" else "cache_ttl_seconds"
    with pytest.raises(FeatureConfigurationError, match=field):
        Mcp(cache_ttl_seconds=ttl, cache_scope=scope)  # type: ignore[arg-type]  # Invalid option value under test.


def test_extensions_reject_other_objects() -> None:
    with pytest.raises(FeatureConfigurationError, match="extensions"):
        Mcp(extensions=("io.modelcontextprotocol/tasks",))  # type: ignore[arg-type]  # Invalid option value under test.


def test_runtime_defaults_preserve_fastmcp_settings() -> None:
    options = Mcp()
    assert options.stateless_http is None
    assert options.mask_error_details is None
    assert options.middleware == ()
