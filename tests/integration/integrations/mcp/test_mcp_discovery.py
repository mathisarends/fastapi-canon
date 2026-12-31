import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastmcp.server.auth import OAuthProxy, RemoteAuthProvider
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from key_value.aio.stores.memory import MemoryStore
from pydantic import AnyHttpUrl
from starlette.routing import Route

from fastapi_canon import Application, Feature
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.mcp import Mcp
from tests.fixtures.mcp import Services

_ORIGIN = "https://portfolio.example.test"
_ISSUER = "https://login.example.test/"


def _proxy(url: str) -> OAuthProxy:
    return OAuthProxy(
        upstream_authorization_endpoint=_ISSUER + "authorize",
        upstream_token_endpoint=_ISSUER + "token",
        upstream_client_id="application",
        upstream_client_secret="test-only-upstream-credential",
        token_verifier=StaticTokenVerifier(tokens={}),
        client_storage=MemoryStore(),
        base_url=url,
    )


def _auth(endpoint: str) -> RemoteAuthProvider:
    return RemoteAuthProvider(
        token_verifier=StaticTokenVerifier(
            tokens={"abc": {"client_id": "test", "scopes": []}}
        ),
        authorization_servers=[AnyHttpUrl(_ISSUER)],
        base_url=_ORIGIN + endpoint,
    )


@pytest.mark.parametrize("factory", [True, False])
@pytest.mark.parametrize("prefix", ["", "/v1"])
def test_challenge_links_to_the_provider_metadata(prefix: str, factory: bool) -> None:
    path = prefix + "/agent"
    options = (
        Mcp(path="/agent", auth_factory=lambda container: _auth(path))
        if factory
        else Mcp(path="/agent", auth=_auth(path))
    )
    app = FastAPI()
    composition = Application(
        features=[Feature(name="portfolio", providers=[lambda: Services([])])],
        prefix=prefix,
        integrations=[options],
    )
    routes = tuple(app.routes)
    assert not composition.check(app).has_errors
    assert tuple(app.routes) == routes

    with TestClient(composition.build(app), base_url=_ORIGIN) as client:
        response = client.post(
            path + "/", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        )
        assert response.status_code == 401
        challenge = response.headers["www-authenticate"]
        match = re.search('resource_metadata="([^"]+)"', challenge)
        assert match is not None, challenge
        url = match[1]
        assert url == _ORIGIN + "/.well-known/oauth-protected-resource" + path + "/"
        metadata = client.get(url)
        assert metadata.status_code == 200
        assert metadata.json()["resource"] == _ORIGIN + path + "/"
        assert metadata.json()["authorization_servers"] == [_ISSUER]
        preflight = client.options(
            url, headers={"Origin": _ORIGIN, "Access-Control-Request-Method": "GET"}
        )
        assert preflight.status_code == 200
        assert client.get("/.well-known/private").status_code == 404


def test_discovery_cannot_shadow_or_be_shadowed_by_an_existing_route() -> None:
    app = FastAPI()

    @app.get("/.well-known/oauth-protected-resource/mcp/")
    async def conflict() -> str:
        return "another resource"

    routes = tuple(app.routes)
    composition = Application(integrations=[Mcp(auth=_auth("/mcp"))])
    assert "canon.mcp.E001" in [issue.code for issue in composition.check(app).issues]
    with pytest.raises(FeatureConfigurationError, match="oauth-protected-resource"):
        composition.build(app)
    assert tuple(app.routes) == routes


def test_discovery_provider_errors_are_reported_before_installation() -> None:
    class Broken(StaticTokenVerifier):
        def get_well_known_routes(self, mcp_path: str | None = None) -> list[Route]:
            raise RuntimeError("private setup details")

    app = FastAPI()
    routes = tuple(app.routes)
    composition = Application(integrations=[Mcp(auth=Broken(tokens={}))])
    issues = composition.check(app).issues
    assert "canon.mcp.E002" in [issue.code for issue in issues]
    assert "private setup details" not in repr(issues)
    assert tuple(app.routes) == routes


def test_only_discovery_paths_can_be_registered_at_the_application_root() -> None:
    async def private() -> None:
        raise AssertionError("This route must stay unregistered")

    class Misconfigured(StaticTokenVerifier):
        def get_well_known_routes(self, mcp_path: str | None = None) -> list[Route]:
            return [Route("/private", private)]

    app = FastAPI()
    routes = tuple(app.routes)
    composition = Application(integrations=[Mcp(auth=Misconfigured(tokens={}))])
    with pytest.raises(FeatureConfigurationError, match="well-known"):
        composition.build(app)
    assert tuple(app.routes) == routes


@pytest.mark.parametrize("prefix", ["", "/api"])
def test_scoped_oauth_discovery_leaves_an_application_oidc_issuer_untouched(
    prefix: str,
) -> None:
    path = prefix + "/mcp"
    app = FastAPI()

    @app.get("/.well-known/openid-configuration")
    async def issuer() -> dict[str, str]:
        return {"issuer": "https://existing.example.test"}

    options = Mcp(auth=_proxy(_ORIGIN + path))
    composition = Application(integrations=[options], prefix=prefix)
    assert not composition.check(app).has_errors
    with TestClient(composition.build(app), base_url=_ORIGIN) as client:
        assert client.get("/.well-known/openid-configuration").json() == {
            "issuer": "https://existing.example.test"
        }
        response = client.get("/.well-known/oauth-authorization-server" + path)
        assert response.status_code == 200
        assert response.json()["issuer"] == _ORIGIN + path
        authorization = response.json()["authorization_endpoint"]
        assert authorization == _ORIGIN + path + "/authorize"
        assert client.get(authorization, follow_redirects=False).status_code == 400
        protected = client.get("/.well-known/oauth-protected-resource" + path + "/")
        assert protected.json()["authorization_servers"] == [_ORIGIN + path]


@pytest.mark.parametrize("url", [_ORIGIN, _ORIGIN + "/mcp", _ORIGIN + "/wrong/mcp"])
def test_oauth_discovery_requires_the_public_mount_path_in_base_url(url: str) -> None:
    app = FastAPI()
    routes = tuple(app.routes)
    composition = Application(prefix="/api", integrations=[Mcp(auth=_proxy(url))])
    issues = composition.check(app).issues
    assert any(
        issue.code == "canon.mcp.E002"
        and "base_url" in issue.message
        and "/api/mcp" in issue.message
        for issue in issues
    )
    with pytest.raises(FeatureConfigurationError, match="base_url"):
        composition.build(app)
    assert tuple(app.routes) == routes


@pytest.mark.parametrize("valid", [False, True])
def test_remote_oauth_checks_the_resource_url_with_the_external_prefix(
    valid: bool,
) -> None:
    auth = RemoteAuthProvider(
        token_verifier=StaticTokenVerifier(tokens={}),
        authorization_servers=[AnyHttpUrl(_ISSUER)],
        base_url=_ORIGIN if valid else _ORIGIN + "/public/mcp",
        resource_base_url=_ORIGIN + ("/public/mcp/" if valid else "/mcp"),
    )
    app = FastAPI()
    composition = Application(prefix="/public", integrations=[Mcp(auth=auth)])
    result = composition.check(app)
    assert result.has_errors is not valid
    assert (
        any("resource_base_url" in issue.message for issue in result.issues)
        is not valid
    )
