import argparse
import sys
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from pathlib import Path
from typing import NamedTuple

from fastapi_canon._version import __version__
from fastapi_canon.configuration import config_path, read_configuration
from fastapi_canon.errors import ConfigurationError


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="fastapi-canon",
        description=(
            "Declare and check Canon applications, export contracts and coordinate "
            "client generation."
        ),
        epilog=(
            "Use COMMAND --help for target syntax, defaults, side effects and exit "
            "policies."
        ),
    )
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    builtin = (
        ("contracts", "Export contracts from the registered application routes"),
        ("check", "Check structure, error contracts or an imported composition"),
        ("rules", "List opt-in structure rules"),
        ("inspect", "Describe an installed application composition"),
        ("explain", "Explain a built-in source, composition or generation diagnostic"),
        ("generate", "Export contracts and generate clients for selected targets"),
        ("serve", "Serve the application with Uvicorn and its Canon logging"),
        ("settings", "Export a dotenv template or validate registered settings"),
        ("skill", "Install the bundled fastapi-canon agent skill in your project"),
        ("worker", "Run the background work of a Worker"),
    )
    arguments = list(sys.argv[1:] if argv is None else argv)
    describe = not arguments or arguments[0] in {"-h", "--help"}
    extensions = {}
    if not arguments or arguments[0] not in dict(builtin):
        from importlib.metadata import entry_points  # noqa: PLC0415 -- built-ins take precedence over plugins

        extensions = {
            point.name: point
            for point in entry_points(group=COMMANDS)
            if point.name not in dict(builtin)
        }
    for name, description in builtin:
        commands.add_parser(name, help=description, add_help=False)
    for name, point in sorted(extensions.items()):
        commands.add_parser(
            name, help=_describe(point.load) if describe else None, add_help=False
        )
    args, remaining = parser.parse_known_args(arguments)
    if args.command in extensions:
        extension: Callable[[Sequence[str]], int] = extensions[args.command].load()
        return extension(remaining)
    return _run_command(args.command, remaining)


COMMANDS = "fastapi_canon.commands"
_SKILL_NAME = "fastapi-canon"


def _describe(load: Callable[[], object]) -> str:
    try:
        command = load()
    except ImportError:
        return "Unavailable; install the extra that provides this command"
    summary = (getattr(command, "__doc__", None) or "").strip().splitlines()
    return summary[0].rstrip(".") if summary else ""


def _run_command(command: str, remaining: Sequence[str]) -> int:
    if command == "settings":
        from .settings import main as settings_main  # noqa: PLC0415 -- load only the requested command

        return settings_main(remaining)
    if command == "rules":
        from .structure import rules  # noqa: PLC0415 -- load only the requested command

        return rules(remaining)
    if command == "serve":
        from .serve import main as serve_main  # noqa: PLC0415 -- load only the requested command

        return serve_main(remaining)
    if command == "worker":
        from .worker import main as worker_main  # noqa: PLC0415 -- load only the requested command

        return worker_main(remaining)
    if command == "skill":
        return _skill_main(remaining)
    return _run_contract_command(command, remaining)


def _run_contract_command(command: str, remaining: Sequence[str]) -> int:
    if command == "contracts":
        from .contracts import main as contracts_main  # noqa: PLC0415 -- load only the requested command

        return contracts_main(remaining)
    if command == "inspect":
        from .composition import main as inspect_main  # noqa: PLC0415 -- load only the requested command

        return inspect_main(remaining, inspect=True)
    if command == "explain":
        from .explanations import main as explain_main  # noqa: PLC0415 -- load only the requested command

        return explain_main(remaining)
    if command == "generate":
        from fastapi_canon.codegen.cli import main as generate_main  # noqa: PLC0415 -- load only the requested command

        return generate_main(remaining)
    return _check_main(remaining)


def _configured(path: Path, *, static: bool) -> int:
    try:
        sections = read_configuration(path).checks
        if not isinstance(sections, dict) or not sections:
            raise ConfigurationError(f"{path}: configure one or more [checks] sections")
        commands: tuple[str, ...] = ("structure", "errors", "composition")
        if unknown := sections.keys() - set(commands):
            raise ConfigurationError(f"{path}: unknown checks: {sorted(unknown)}")
        if static:
            commands = ("structure", "errors")
            if sections.keys().isdisjoint(commands):
                raise ConfigurationError(
                    f"{path}: configure [checks.structure] or [checks.errors]"
                )
    except (OSError, ValueError) as error:
        print(f"fastapi-canon check: {error}", file=sys.stderr)
        return 2
    status = 0
    for kind in commands:
        if kind in sections:
            status = max(status, _check_main([kind, "--config", str(path)]))
            if status == 2:
                break
    return status


def _check_main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="fastapi-canon check",
        description=(
            "Structure and error checks never import application code. Composition "
            "checking imports its target modules. Without a subcommand, run the "
            "explicit [checks] sections of the project configuration."
        ),
    )
    parser.add_argument(
        "--config",
        action="append",
        type=Path,
        help="Run the configured check sections of a project file. Repeatable.",
    )
    parser.add_argument(
        "--static",
        action="store_true",
        help="Run only the sections that never import application code",
    )
    commands = parser.add_subparsers(dest="kind")
    commands.add_parser(
        "structure", help="Check opt-in source conventions", add_help=False
    )
    commands.add_parser("errors", help="Check source error contracts", add_help=False)
    commands.add_parser(
        "composition", help="Check an application composition", add_help=False
    )
    args, remaining = parser.parse_known_args(argv)
    if args.kind is None:
        if remaining:
            parser.error(f"unexpected arguments: {' '.join(remaining)}")
        paths = args.config or [config_path()]
        return max(_configured(path, static=args.static) for path in paths)
    if args.config is not None:
        parser.error("Pass --config after the check name to run a single check.")
    if args.static:
        parser.error("--static selects configured sections. Omit the check name.")
    if args.kind == "structure":
        from .structure import main as structure_main  # noqa: PLC0415 -- load only the requested command

        return structure_main(remaining)
    if args.kind == "composition":
        from .composition import main as composition_main  # noqa: PLC0415 -- load only the requested command

        return composition_main(remaining)
    from fastapi_canon.checks.cli import main as check_main  # noqa: PLC0415 -- load only the requested command

    return check_main(remaining)


def _skill_main(argv: Sequence[str]) -> int:
    from importlib.resources import as_file, files  # noqa: PLC0415 -- only skill installation reads resources

    parser = argparse.ArgumentParser(prog="fastapi-canon skill")
    commands = parser.add_subparsers(dest="command", required=True)
    install = commands.add_parser("install", help="Copy the bundled skill")
    install.add_argument(
        "--destination",
        type=Path,
        help="Install only into this skill directory instead of .agents and .claude",
    )
    install.add_argument(
        "--force",
        action="store_true",
        help="Replace an installed fastapi-canon skill, including obsolete resources",
    )
    args = parser.parse_args(argv)
    destinations = (
        [args.destination]
        if args.destination is not None
        else [
            Path(".agents/skills/fastapi-canon"),
            Path(".claude/skills/fastapi-canon"),
        ]
    )
    source = files("fastapi_canon").joinpath("skills", "fastapi-canon")
    try:
        with as_file(source) as source_path:
            _install_skill(source_path, destinations, force=args.force)
    except (OSError, ConfigurationError) as exc:
        print(f"Could not install skill: {exc}", file=sys.stderr)
        return 2
    for destination in destinations:
        print(
            f"Installed fastapi-canon skill (Canon {__version__}) "
            f"in {destination.resolve()}"
        )
    return 0


def _install_skill(source: Path, destinations: Sequence[Path], *, force: bool) -> None:
    import shutil  # noqa: PLC0415 -- only skill installation copies files
    from tempfile import TemporaryDirectory  # noqa: PLC0415 -- stage the skill before replacement

    _check_destinations(source, destinations, force=force)
    with ExitStack() as stack:
        prepared: list[_StagedSkill] = []
        for destination in destinations:
            destination.parent.mkdir(parents=True, exist_ok=True)
            temporary = Path(
                stack.enter_context(
                    TemporaryDirectory(prefix=".canon-skill-", dir=destination.parent)
                )
            )
            staged, backup = temporary / "skill", temporary / "previous"
            shutil.copytree(source, staged)
            prepared.append(_StagedSkill(destination, staged, backup))
        _replace_destinations(prepared)


def _check_destinations(
    source: Path, destinations: Sequence[Path], *, force: bool
) -> None:
    resolved = [destination.resolve() for destination in destinations]
    if len(set(resolved)) != len(resolved):
        raise ConfigurationError("Skill destinations must be distinct directories")
    current = Path.cwd().resolve()
    for destination, target in zip(destinations, resolved, strict=True):
        if destination.is_symlink() or destination.is_junction():
            raise ConfigurationError(
                f"Skill destination must not be a link: {destination}"
            )
        if current.is_relative_to(target) or source.resolve().is_relative_to(target):
            raise ConfigurationError(
                f"Skill destination contains the project or bundle: {target}"
            )
        if not destination.exists():
            continue
        if not destination.is_dir():
            raise ConfigurationError(f"{destination} is not a directory")
        if not _is_replaceable(destination):
            raise ConfigurationError(
                f"{destination} is not a {_SKILL_NAME} skill. {_repair(destination)}"
            )
        if not force:
            raise ConfigurationError(
                f"{destination} already exists; use --force to replace a skill "
                "directory"
            )


def _repair(destination: Path) -> str:
    skills = destination
    if (destination / "SKILL.md").exists():
        skills = destination.parent
    suggestion = skills / _SKILL_NAME
    if _SKILL_NAME in {destination.name, skills.name}:
        return "Move it away first."
    return f"Did you mean --destination {suggestion.as_posix()}?"


def _is_replaceable(directory: Path) -> bool:
    if not any(directory.iterdir()):
        return True
    skill = next(
        (path for path in directory.iterdir() if path.name == "SKILL.md"), None
    )
    if skill is None or not skill.is_file():
        return False
    first, *lines = skill.read_text("utf-8", errors="replace").split("\n")
    if first != "---" or "---" not in lines:
        return False
    header = lines[: lines.index("---")]
    names = [line for line in header if line.startswith("name:")]
    return names == [f"name: {_SKILL_NAME}"]


class _StagedSkill(NamedTuple):
    destination: Path
    staged: Path
    backup: Path


def _replace_destinations(prepared: Sequence[_StagedSkill]) -> None:
    try:
        for destination, staged, backup in prepared:
            if destination.exists():
                destination.rename(backup)
            staged.rename(destination)
    except OSError:
        for destination, staged, backup in reversed(prepared):
            if not staged.exists():
                destination.rename(staged)
            if backup.exists():
                backup.rename(destination)
        raise
