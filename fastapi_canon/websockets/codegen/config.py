from __future__ import annotations

import argparse
import sys
from pathlib import Path

from fastapi_canon.errors import ConfigurationError
from fastapi_canon.websockets.contract import (
    ServerVariable,
    ServerVariableName,
)
from fastapi_canon.websockets.schema import (
    load_contract_source,
    render_contract,
)

from .arguments import LANGUAGES


def config_arguments(
    base: Path,
    client: object,
    *,
    check: bool,
    default_schema: Path | None = None,
) -> argparse.Namespace:
    if not isinstance(client, dict):
        raise TypeError("entry must be a table")
    if "schema" not in client and default_schema is None:
        raise ConfigurationError("schema is required without a [contract] table")
    language = client["language"]
    if language not in LANGUAGES:
        raise ConfigurationError(f"language must be one of {LANGUAGES!r}")
    if language != "python" and (
        client.get("extra_files") or client.get("extra_exports")
    ):
        raise ConfigurationError(
            "extra_files and extra_exports require language='python'"
        )
    api_names = client.get("api_names", {})
    if not isinstance(api_names, dict) or not all(
        isinstance(key, str) and isinstance(value, str)
        for key, value in api_names.items()
    ):
        raise TypeError("api_names must be a string-to-string table")
    return argparse.Namespace(
        schema=(
            base / _config_string(client, "schema")
            if "schema" in client
            else default_schema
        ),
        language=language,
        output=base / _config_string(client, "output"),
        package=client.get("package"),
        client_name=client.get("client_name"),
        transport_module=client.get("transport_module", "../transport"),
        api_root=client.get("api_root"),
        api_name=list(api_names.items()),
        check=check,
        with_transport=client.get("with_transport"),
        extra_files=tuple(
            base / item for item in _config_string_list(client, "extra_files")
        ),
        extra_exports=_config_string_list(client, "extra_exports"),
        bindings=_config_string_list(client, "bindings"),
    )


def config_contract(base: Path, contract: object) -> tuple[Path, str]:
    if not isinstance(contract, dict):
        raise TypeError("contract must be a table")
    source_name = _config_string(contract, "source")
    output = base / _config_string(contract, "output")
    base_url = contract.get("base_url")
    if base_url is not None and not isinstance(base_url, str):
        raise TypeError("contract.base_url must be a string")
    sys.path.insert(0, str(base))
    try:
        source = load_contract_source(
            source_name,
            base_url=base_url,
            variables=_config_variables(contract.get("variables")),
        )
    finally:
        sys.path.pop(0)
    servers = contract.get("servers")
    if servers is not None:
        if not isinstance(servers, dict) or not all(
            isinstance(name, str) and isinstance(url, str)
            for name, url in servers.items()
        ):
            raise TypeError("contract.servers must be a string-to-string table")
        server_entries = tuple(
            {"name": name, "url": url} for name, url in servers.items()
        )
    else:
        server_entries = None
    content = render_contract(
        source,
        title=contract.get("title"),
        description=contract.get("description"),
        servers=server_entries,
    )
    return output, content


def _config_string_list(client: dict[str, object], key: str) -> tuple[str, ...]:
    value = client.get(key, ())
    if not isinstance(value, list | tuple) or not all(
        isinstance(item, str) and item for item in value
    ):
        raise TypeError(f"{key} must be a list of non-empty strings")
    return tuple(value)


def _config_string(client: dict[str, object], key: str) -> str:
    value = client[key]
    if not isinstance(value, str) or not value:
        raise TypeError(f"{key} must be a non-empty string")
    return value


def _config_variables(value: object) -> dict[ServerVariableName, ServerVariable] | None:
    if value is None:
        return None
    if not isinstance(value, dict) or not all(
        isinstance(name, str) and isinstance(default, str)
        for name, default in value.items()
    ):
        raise TypeError("contract.variables must be a string-to-string table")
    return {name: ServerVariable(default=default) for name, default in value.items()}
