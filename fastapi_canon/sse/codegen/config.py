import sys
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from .openapi import ContractError

_CONFIG_KEYS = {"app", "schema", "clients"}
CONFIG_TABLE = "tool.fastapi-canon.sse"
_CLIENT_KEYS = {
    "language",
    "output",
    "python-http-client",
    "strict",
    "allow-diagnostics",
    "diagnostics",
    "include-operations",
}


@dataclass(frozen=True, slots=True, kw_only=True)
class _ClientConfig:
    language: str
    output: str
    python_http_client: str | None
    include_operations: tuple[str, ...]
    strict: bool
    allow_diagnostics: str | None
    diagnostics: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class _SyncConfig:
    schema: str
    app: str | None
    clients: tuple[_ClientConfig, ...]


def load_config(path: Path) -> _SyncConfig:
    config = _config_table(path)
    if unknown := set(config) - _CONFIG_KEYS:
        raise ContractError(
            f"Unknown [{CONFIG_TABLE}] keys: {', '.join(sorted(unknown))}"
        )
    schema, app = config.get("schema"), config.get("app")
    if not isinstance(schema, str):
        raise ContractError(f"[{CONFIG_TABLE}] requires schema = '<path>'")
    if app is not None and not isinstance(app, str):
        raise ContractError(f"[{CONFIG_TABLE}] app must be 'module:attribute'")
    tables = config.get("clients", [])
    if not isinstance(tables, list):
        raise ContractError(f"Use [[{CONFIG_TABLE}.clients]] tables for clients")
    clients = tuple(
        _client_config(table, f"{CONFIG_TABLE}.clients[{index}]")
        for index, table in enumerate(cast(list[object], tables))
    )
    if not clients and app is None:
        raise ContractError(f"[{CONFIG_TABLE}] configures neither app nor clients")
    return _SyncConfig(schema=schema, app=app, clients=clients)


# smelt: ignore-next[typing/untyped-dict-return] -- raw TOML, parsed by callers
def _config_table(path: Path) -> Mapping[str, object]:
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ContractError(f"Invalid TOML in {path}: {exc}") from exc
    tool: object = document.get("tool", {})
    tables = cast(dict[str, object], tool) if isinstance(tool, dict) else {}
    raw_canon = tables.get("fastapi-canon", {})
    canon = cast(dict[str, object], raw_canon) if isinstance(raw_canon, dict) else {}
    config = canon.get("sse")
    if "fastapi-streams" in tables:
        print(
            "DeprecationWarning: [tool.fastapi-streams] is deprecated; "
            f"use [{CONFIG_TABLE}] (legacy support lasts one transition release).",
            file=sys.stderr,
        )
        if "sse" not in canon:
            config = tables["fastapi-streams"]
    if not isinstance(config, dict):
        raise ContractError(f"{path} has no [{CONFIG_TABLE}] table")
    return cast(dict[str, object], config)


def _client_config(table: object, where: str) -> _ClientConfig:
    if not isinstance(table, dict):
        raise ContractError(f"{where} must be a table")
    client = cast(dict[str, object], table)
    if unknown := set(client) - _CLIENT_KEYS:
        raise ContractError(f"Unknown {where} keys: {', '.join(sorted(unknown))}")
    language = client.get("language")
    if not isinstance(language, str) or language not in {"typescript", "python"}:
        raise ContractError(f"{where}.language must be 'typescript' or 'python'")
    output = _optional_string(client, "output", where)
    python_http_client = _optional_string(client, "python-http-client", where)
    allow_diagnostics = _optional_string(client, "allow-diagnostics", where)
    diagnostics = _optional_string(client, "diagnostics", where)
    if output is None:
        raise ContractError(f"{where} requires output = '<directory>'")
    include_operations = _included_operations(client, where)
    strict = client.get("strict", False)
    if not isinstance(strict, bool):
        raise ContractError(f"{where}.strict must be a boolean")
    return _ClientConfig(
        language=language,
        output=output,
        python_http_client=python_http_client,
        include_operations=include_operations,
        strict=strict,
        allow_diagnostics=allow_diagnostics,
        diagnostics=diagnostics,
    )


def _optional_string(client: Mapping[str, object], key: str, where: str) -> str | None:
    value = client.get(key)
    if value is not None and not isinstance(value, str):
        raise ContractError(f"{where}.{key} must be a string")
    return value


def _included_operations(client: Mapping[str, object], where: str) -> tuple[str, ...]:
    if "include-operations" not in client:
        return ()
    selections = client["include-operations"]
    items = cast(list[object], selections) if isinstance(selections, list) else []
    names = tuple(item for item in items if isinstance(item, str) and item)
    if not names or len(set(names)) != len(items):
        raise ContractError(f"{where}.include-operations requires unique nonempty IDs")
    return names
