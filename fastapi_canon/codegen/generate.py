import difflib
import io
import json
import shutil
import subprocess
from collections.abc import Callable, Mapping
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from fastapi_canon.contracts import Contracts, ContractSelection, export_contracts
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.targets import application_path, open_application

from .config import Configuration
from .errors import GeneratedOutputError, GenerationError
from .generators import (
    ApplicationGenerator,
    TargetConfig,
    contract_kinds,
    load_generator,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class StepResult:
    name: str
    status: str
    changes: tuple[str, ...] = ()
    diff: str = ""
    output: str = ""


def generate(
    config: Configuration,
    *,
    targets: tuple[str, ...] = (),
    native: bool = False,
    offline: bool = False,
    check: bool = False,
    diff: bool = False,
) -> tuple[StepResult, ...]:
    check = check or diff
    selected = _select_targets(config, targets, native=native)
    root = config.path.parent
    contracts: dict[Path, str] = {}
    reference = None if offline else config.app
    if reference is None:
        filtered = _bundle_contracts(config, selected, contracts, app=None)
        filenames: set[str] = set()
        for target in selected:
            if target.generator != "external" and target.name not in filtered:
                if target.generator == "app-sdk":
                    filenames.update(target.sdk_contracts)
                    continue
                generator = load_generator(target.generator)
                filenames.add(generator.contract)
                if isinstance(generator, ApplicationGenerator):
                    filenames.update(generator.optional_contracts)
        documents = {
            kind: json.loads(path.read_text(encoding="utf-8"))
            for kind in filenames
            if (path := config.contracts / f"{kind}.json").is_file()
        }
    else:
        with (
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
            open_application(reference, root=root) as app,
        ):
            documents = dict(export_contracts(app).documents)
            filtered = _bundle_contracts(config, selected, contracts, app=app)
        for kind in sorted(contract_kinds() | documents.keys()):
            document = documents.get(kind)
            text = "" if document is None else _json(document)
            contracts[config.contracts / f"{kind}.json"] = text
    documents = {
        kind: json.loads(_json(document)) for kind, document in documents.items()
    }
    changed = tuple(path for path, text in contracts.items() if _changed(path, text))
    if check and changed:
        contract_status = "drift"
    elif changed:
        contract_status = "updated"
    else:
        contract_status = "current"
    contract_result = StepResult(
        name="contracts",
        status=contract_status,
        changes=tuple(str(path) for path in changed),
        diff=_diff(contracts, changed) if diff else "",
    )
    if check and changed:
        return (
            contract_result,
            *(
                StepResult(
                    name=target.name,
                    status="blocked",
                    output="Exported contracts are stale; regenerate before checking dependent clients.",
                )
                for target in selected
            ),
        )
    prepared = []
    for target in selected:
        if target.generator != "external":
            source = filtered.get(target.name)
            inputs = dict(source.documents) if source is not None else documents
            with application_path(root) if target.bindings else nullcontext():
                expected, writer = _render(target, inputs, config.contracts)
            assert target.output is not None
            for name in expected:
                _regular(target.output / name)
            paths = writer(check=True)
            prepared.append((target, expected, writer, paths))
    for path in contracts:
        _regular(path)
    if not check:
        for path in changed:
            if contracts[path]:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(contracts[path], encoding="utf-8", newline="\n")
            else:
                path.unlink()
    results = [contract_result]
    for target in selected:
        if target.generator == "external":
            results.append(_external(target, root, check=check))
            continue
        _, expected, writer, paths = next(
            item for item in prepared if item[0] == target
        )
        assert target.output is not None
        report = (
            _diff(
                {target.output / name: text for name, text in expected.items()}, paths
            )
            if diff
            else ""
        )
        if not check:
            writer(check=False)
        if check and paths:
            status = "drift"
        elif paths:
            status = "updated"
        else:
            status = "current"
        results.append(
            StepResult(
                name=target.name,
                status=status,
                changes=tuple(str(path) for path in paths),
                diff=report,
            )
        )
    return tuple(results)


def _bundle_contracts(
    config: Configuration,
    targets: tuple[TargetConfig, ...],
    contracts: dict[Path, str],
    *,
    app: FastAPI | None,
) -> dict[str, Contracts]:
    result: dict[str, Contracts] = {}
    for target in targets:
        if not target.include_bundles:
            continue
        names = list(target.include_bundles)
        path = config.contracts / "bundles" / f"{target.name}.json"
        if app is None:
            _regular(path)
            snapshot = json.loads(path.read_bytes()) if path.is_file() else {}
            if (
                not isinstance(snapshot, dict)
                or snapshot.get("bundles") != names
                or not isinstance(snapshot.get("documents"), dict)
            ):
                raise GenerationError(
                    f"Run generate without --offline to export include-bundles for target {target.name}"
                )
        else:
            selection = ContractSelection(bundles=tuple(names))
            exported = export_contracts(app, selection=selection)
            text = _json({"bundles": names, "documents": dict(exported.documents)})
            contracts[path] = text
            snapshot = json.loads(text)
        result[target.name] = Contracts(documents=snapshot["documents"])
    return result


def _select_targets(
    config: Configuration, targets: tuple[str, ...], *, native: bool
) -> tuple[TargetConfig, ...]:
    if native and targets:
        raise ConfigurationError(
            "Select either native targets or named targets, not both"
        )
    if native:
        selected = tuple(
            target for target in config.targets if target.generator != "external"
        )
        if not selected:
            raise ConfigurationError("Configuration has no native generation targets")
        return selected
    selected = tuple(
        target for target in config.targets if not targets or target.name in targets
    )
    if not selected or set(targets) - {target.name for target in selected}:
        raise ConfigurationError("Unknown generation target")
    return selected


def _render(
    target: TargetConfig, documents: dict[str, Any], contracts: Path
) -> tuple[Mapping[str, str], Callable[..., tuple[Path, ...]]]:
    generator = load_generator(target.generator)
    if target.generator != "app-sdk" and generator.contract not in documents:
        raise ConfigurationError(
            f"Target {target.name} needs a registered {generator.contract} contract "
            f"or a saved {contracts / generator.contract}.json"
        )
    if isinstance(generator, ApplicationGenerator):
        rendering = generator.render_application(target, documents, contracts)
    else:
        rendering = generator.render(target, documents[generator.contract], contracts)
    return rendering.files, rendering.write


def _external(target: TargetConfig, root: Path, *, check: bool) -> StepResult:
    command = target.check_command if check else target.generate_command
    executable = shutil.which(command[0])
    if executable is None:
        return StepResult(
            name=target.name,
            status="error",
            output=f"Executable not found: {command[0]}",
        )
    try:
        result = subprocess.run(
            [executable, *command[1:]],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
            timeout=target.timeout_seconds,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return StepResult(
            name=target.name,
            status="error",
            output=f"External command failed ({type(error).__name__})",
        )
    if result.returncode == 0:
        status = "current" if check else "success"
    elif check and result.returncode == 1:
        status = "drift"
    else:
        status = "error"
    return StepResult(
        name=target.name, status=status, output=result.stdout + result.stderr
    )


def _json(value: Any) -> str:
    return (
        json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False)
        + "\n"
    )


def _changed(path: Path, expected: str) -> bool:
    _regular(path)
    if not expected:
        return path.exists()
    return not path.is_file() or path.read_bytes() != expected.encode("utf-8")


def _regular(path: Path) -> None:
    if any(parent.is_symlink() for parent in (path, *path.parents)) or (
        path.exists() and not path.is_file()
    ):
        raise GeneratedOutputError(
            f"Generated output must be a regular file without symlinks: {path}"
        )


def _diff(expected: dict[Path, str], changed: tuple[Path, ...]) -> str:
    parts = []
    for path in changed:
        current = path.read_bytes().decode("utf-8") if path.is_file() else ""
        desired = expected.get(path, "")
        normalized = current.replace("\r\n", "\n").replace("\r", "\n")
        if current != desired and normalized == desired:
            parts.append(f"{path}: only line endings differ (expected LF)\n")
            continue
        parts.extend(
            difflib.unified_diff(
                normalized.splitlines(True),
                desired.splitlines(True),
                fromfile=str(path),
                tofile=str(path),
            )
        )
    return "".join(parts)
