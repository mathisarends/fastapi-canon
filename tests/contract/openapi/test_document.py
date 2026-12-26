from typing import Any, cast

import pytest
from fastapi import FastAPI
from openapi_spec_validator import OpenAPIV31SpecValidator

from fastapi_canon import export_contracts
from fastapi_canon.codegen.openapi import ContractError, validate_contract

_OK = {"responses": {"200": {"description": "OK"}}}
_ITEM = ("paths", "/items/{item_id}")
_POST = (*_ITEM, "post")
_PARAMETERS = (*_POST, "parameters")
_UPLOAD = (*_POST, "requestBody", "content", "multipart/form-data")
_RESPONSE = (*_POST, "responses", "200")
_MEDIA = (*_RESPONSE, "content", "application/json")
_LOGIN = ("components", "securitySchemes", "login")
_FORM = {"application/x-www-form-urlencoded": {"schema": {}}}
_DEVICE = {"deviceAuthorizationUrl": "/device", "tokenUrl": "/token", "scopes": {}}


def openapi_3_1() -> dict[str, Any]:
    return {
        "openapi": "3.1.0",
        "info": {"title": "Items", "version": "1"},
        "servers": [{"url": "/"}],
        "tags": [{"name": "items", "description": "Items"}],
        "paths": {
            "/items/{item_id}": {
                "post": {
                    "x-owner": "catalog",
                    "parameters": [
                        {
                            "name": "item_id",
                            "in": "path",
                            "required": True,
                            "schema": {"type": "string"},
                        },
                        {"name": "session", "in": "cookie", "schema": {}},
                        {"$ref": "#/components/parameters/Page"},
                    ],
                    "requestBody": {
                        "content": {
                            "multipart/form-data": {
                                "schema": {"type": "object"},
                                "encoding": {"file": {"contentType": "image/png"}},
                                "examples": {"empty": {"value": {}}},
                            }
                        }
                    },
                    "responses": {
                        "200": {
                            "description": "OK",
                            "headers": {"X-Rate": {"schema": {"type": "integer"}}},
                            "content": {"application/json": {"schema": {}}},
                            "links": {"next": {"operationId": "next"}},
                        },
                        "404": {"$ref": "#/components/responses/Missing"},
                    },
                    "callbacks": {"done": {"{$request.body#/url}": {"post": _OK}}},
                }
            }
        },
        "webhooks": {"created": {"post": _OK}},
        "components": {
            "parameters": {
                "Page": {
                    "name": "page",
                    "in": "query",
                    "allowReserved": True,
                    "schema": {"type": "integer"},
                }
            },
            "responses": {"Missing": {"description": "Missing"}},
            "pathItems": {"Shared": {"get": _OK}},
            "securitySchemes": {
                "login": {
                    "type": "oauth2",
                    "flows": {"password": {"tokenUrl": "/token", "scopes": {}}},
                }
            },
        },
    }


def exported(document: dict[str, Any]) -> dict[str, Any]:
    app = FastAPI()
    cast(Any, app).openapi = lambda: document
    result = export_contracts(app).openapi
    assert result is not None
    return result


def test_document_with_only_3_1_fields_keeps_openapi_3_1() -> None:
    document = exported(openapi_3_1())

    assert document["openapi"] == "3.1.0"
    OpenAPIV31SpecValidator(document).validate()
    validate_contract(document)


@pytest.mark.parametrize(
    ("path", "value"),
    [
        pytest.param(("$self",), "https://example.test/openapi", id="self"),
        pytest.param(("tags", 0, "summary"), "Items", id="tag-summary"),
        pytest.param(("tags", 0, "parent"), "catalog", id="tag-parent"),
        pytest.param(("tags", 0, "kind"), "nav", id="tag-kind"),
        pytest.param(("servers", 0, "name"), "main", id="server-name"),
        pytest.param((*_ITEM, "query"), _OK, id="query-operation"),
        pytest.param(
            (*_ITEM, "additionalOperations"), {"COPY": _OK}, id="other-operation"
        ),
        pytest.param(
            (*_PARAMETERS, 2),
            {"name": "filter", "in": "querystring", "content": _FORM},
            id="querystring",
        ),
        pytest.param((*_PARAMETERS, 1, "style"), "cookie", id="cookie-style"),
        pytest.param((*_PARAMETERS, 0, "allowReserved"), True, id="reserved-path"),
        pytest.param((*_MEDIA, "itemSchema"), {}, id="item-schema"),
        pytest.param(
            (*_MEDIA, "itemEncoding"), {"contentType": "image/png"}, id="item-encoding"
        ),
        pytest.param(
            (*_MEDIA, "prefixEncoding"),
            [{"contentType": "image/png"}],
            id="prefix-encoding",
        ),
        pytest.param((*_MEDIA, "description"), "Items", id="media-description"),
        pytest.param(
            ("components", "mediaTypes"), {"Items": {"schema": {}}}, id="media-types"
        ),
        pytest.param(
            (*_UPLOAD, "encoding", "file", "encoding"),
            {"part": {"contentType": "text/plain"}},
            id="nested-encoding",
        ),
        pytest.param(
            (*_UPLOAD, "examples", "empty"), {"dataValue": {}}, id="data-value"
        ),
        pytest.param(
            (*_UPLOAD, "examples", "empty"),
            {"serializedValue": "{}"},
            id="serialized-value",
        ),
        pytest.param((*_RESPONSE, "summary"), "OK", id="response-summary"),
        pytest.param(
            ("components", "responses", "Missing"), {}, id="response-description"
        ),
        pytest.param(
            (*_RESPONSE, "headers", "X-Rate"),
            {"content": {"application/json": {"itemSchema": {}}}},
            id="header-content",
        ),
        pytest.param(
            (*_RESPONSE, "links", "next", "server"),
            {"url": "/", "name": "main"},
            id="link-server",
        ),
        pytest.param((*_LOGIN, "deprecated"), True, id="scheme-deprecated"),
        pytest.param(
            (*_LOGIN, "oauth2MetadataUrl"), "https://example.test", id="oauth-metadata"
        ),
        pytest.param(
            (*_LOGIN, "flows", "deviceAuthorization"), _DEVICE, id="device-flow"
        ),
        pytest.param(
            (*_POST, "callbacks", "done", "{$request.body#/url}", "query"),
            _OK,
            id="callback",
        ),
        pytest.param(("webhooks", "created", "query"), _OK, id="webhook"),
        pytest.param(
            ("components", "pathItems", "Shared", "query"), _OK, id="shared-path"
        ),
    ],
)
def test_openapi_3_2_construct_exports_openapi_3_2(
    path: tuple[str | int, ...], value: object
) -> None:
    source = openapi_3_1()
    owner: Any = source
    for step in path[:-1]:
        owner = owner[step]
    owner[path[-1]] = value

    document = exported(source)

    assert document["openapi"] == "3.2.0"
    validate_contract(document)
    with pytest.raises(ContractError, match=r"Invalid OpenAPI 3\.1"):
        validate_contract({**document, "openapi": "3.1.0"})
