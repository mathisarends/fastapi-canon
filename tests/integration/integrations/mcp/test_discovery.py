import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastmcp.server.auth import RemoteAuthProvider
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from pydantic import AnyHttpUrl
from starlette.routing import Route

from fastapi_canon import Composition, Feature
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.mcp import Mcp
from tests.fixtures.mcp import Services

_ORIGIN = "https://portfolio.example.test"
_ISSUER = "https://login.example.test/"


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
    composition = Composition(
        features=[Feature(name="portfolio", providers=[lambda: Services([])])],
        prefix=prefix,
        mcp=options,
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
    composition = Composition(mcp=Mcp(auth=_auth("/mcp")))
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
    composition = Composition(mcp=Mcp(auth=Broken(tokens={})))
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
    composition = Composition(mcp=Mcp(auth=Misconfigured(tokens={})))
    with pytest.raises(FeatureConfigurationError, match="well-known"):
        composition.build(app)
    assert tuple(app.routes) == routes
