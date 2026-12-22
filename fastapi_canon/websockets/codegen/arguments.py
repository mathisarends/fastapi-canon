from __future__ import annotations

import argparse
from pathlib import Path
from typing import NamedTuple

LANGUAGES = ("python", "typescript")


def argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fastapi-canon websockets",
        description="Render RPC contracts and generate typed clients from them.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    _add_schema_command(commands)
    _add_generate_command(commands)
    return parser


def _add_schema_command(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    schema = commands.add_parser(
        "schema",
        help="Render the contract of a protocol.",
        description=(
            "Render a FastAPI application or RpcContract as the contract "
            "clients are generated from. The source is named as "
            "module:attribute and imported from the current directory."
        ),
    )
    schema.add_argument(
        "source", help="FastAPI application or RpcContract, as module:attribute."
    )
    schema.add_argument(
        "--output",
        type=Path,
        required=True,
        help="File the contract is written to.",
    )
    schema.add_argument(
        "--title",
        help="Title of the API; defaults to the source's title.",
    )
    schema.add_argument("--description", help="Description of the API.")
    schema.add_argument(
        "--server",
        action="append",
        default=[],
        metavar="NAME=URL",
        help="Server the API is reachable at; repeatable.",
    )
    schema.add_argument(
        "--check",
        action="store_true",
        help="Report an out-of-date contract instead of writing it.",
    )


def _add_generate_command(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    generate = commands.add_parser("generate", help="Generate a client package.")
    generate.add_argument(
        "schema", nargs="?", type=Path, help="OpenRPC document to read."
    )
    generate.add_argument(
        "--language",
        choices=LANGUAGES,
        help="Target language for the generated client.",
    )
    generate.add_argument(
        "--output",
        type=Path,
        help="Directory of the generated package.",
    )
    generate.add_argument(
        "--config",
        type=Path,
        help="TOML manifest describing multiple client generation jobs.",
    )
    generate.add_argument(
        "--package",
        help="Import root of the generated package (default: the output directory).",
    )
    generate.add_argument(
        "--transport-module",
        default="../transport",
        help=('TypeScript module exporting RpcTransport (default: "../transport").'),
    )
    generate.add_argument(
        "--client-name",
        help="Name of the generated client class (default: derived from info.title).",
    )
    generate.add_argument(
        "--api-root",
        help="Explicit common wire prefix to omit from the public API tree.",
    )
    generate.add_argument(
        "--api-name",
        action="append",
        default=[],
        type=_name_mapping,
        metavar="PATH=NAME",
        help="Rename an API path or segment; repeatable.",
    )
    generate.add_argument(
        "--with-transport",
        choices=("websocket",),
        help="Generate a ready-to-use transport implementation.",
    )
    generate.add_argument(
        "--binding",
        action="append",
        default=[],
        dest="bindings",
        metavar="NAME",
        help=(
            "Typed client binding for a socket protocol: an entry point name "
            "such as 'cdp' or module:attribute; repeatable."
        ),
    )
    generate.add_argument(
        "--check",
        action="store_true",
        help="Report out-of-date files instead of writing them.",
    )


def _name_mapping(value: str) -> _NameMapping:
    path, separator, name = value.partition("=")
    if not separator or not path or not name:
        raise argparse.ArgumentTypeError(f"Expected path=name, got {value!r}")
    return _NameMapping(path, name)


class _NameMapping(NamedTuple):
    path: str
    name: str
