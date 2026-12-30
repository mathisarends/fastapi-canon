import difflib
import io
import json
import shutil
import subprocess
import warnings
from collections.abc import Callable, Collection, Mapping
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from fastapi_canon.contracts import Contracts, ContractSelection
from fastapi_canon.contracts.export import export_contracts
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.openapi import BrandWarning
from fastapi_canon.targets import application_path, open_application

from .config import Configuration
from .errors import GenerationError
from .registry import (
    ApplicationGenerator,
    TargetConfig,
    contract_kinds,
    load_generator,
)
from .writer import require_regular_output


@dataclass(frozen=True, slots=True, kw_only=True)
class StepResult:
    name: str
    status: str
    changes: tuple[str, ...] = ()
    diff: str = ""
    output: str = ""


def generate(  # noqa: C901, PLR0912, PLR0915 -- runs the generation steps in order
    config: Configuration,
    *,
    targets: tuple[str, ...] = (),
    offline: bool = False,
    check: bool = False,
    diff: bool = False,
) -> tuple[StepResult, ...]:
    check = check or diff
    selected = _select_targets(config, targets)
    root = config.path.parent
    contracts: dict[Path, str] = {}
    diagnostics = ""
    reference = None if offline else config.app
    if reference is None:
        filtered = _feature_contracts(config, selected, contracts, app=None)
        documents = {
            kind: json.loads(path.read_text(encoding="utf-8"))
            for kind in _required_contracts(selected, filtered=filtered.keys())
            if (path := config.contracts / f"{kind}.json").is_file()
        }
    else:
        with (
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
            open_application(reference, root=root) as app,
            warnings.catch_warnings(record=True) as caught,
        ):
            warnings.simplefilter("always", BrandWarning)
            documents = dict(export_contracts(app).documents)
            filtered = _feature_contracts(config, selected, contracts, app=app)
        messages = {
            f"warning: {item.message}"
            for item in caught
            if item.category is BrandWarning
        }
        diagnostics = "\n".join(sorted(messages))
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
        output=diagnostics,
    )
    if check and changed:
        return (
            contract_result,
            *(
                StepResult(
                    name=target.name,
                    status="blocked",
                    output=(
                        "Exported contracts are stale; regenerate before checking "
                        "dependent clients."
                    ),
                )
                for target in selected
            ),
        )
    prepared = []
    for target in selected:
        if target.generator != "external":
            source = filtered.get(target.name)
            inputs = dict(source.documents) if source is not None else documents
            render_target = (
                replace(target, diagnostics=None)
                if check and target.diagnostics is not None
                else target
            )
            with application_path(root) if target.bindings else nullcontext():
                expected, writer = _render(render_target, inputs, config.contracts)
            assert target.output is not None
            for name in expected:
                require_regular_output(target.output / name)
            paths = writer(check=True)
            prepared.append((target, expected, writer, paths))
    for path in contracts:
        require_regular_output(path)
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


def _required_contracts(
    targets: tuple[TargetConfig, ...], *, filtered: Collection[str]
) -> set[str]:
    filenames: set[str] = set()
    for target in targets:
        if target.generator == "external" or target.name in filtered:
            continue
        if target.generator == "app-sdk":
            filenames.update(target.sdk_contracts)
            continue
        generator = load_generator(target.generator)
        filenames.add(generator.contract)
        if isinstance(generator, ApplicationGenerator):
            filenames.update(generator.optional_contracts)
    return filenames


def _feature_contracts(
    config: Configuration,
    targets: tuple[TargetConfig, ...],
    contracts: dict[Path, str],
    *,
    app: FastAPI | None,
) -> dict[str, Contracts]:
    result: dict[str, Contracts] = {}
    for target in targets:
        if not target.include_features:
            continue
        names = list(target.include_features)
        path = config.contracts / "features" / f"{target.name}.json"
        if app is None:
            require_regular_output(path)
            snapshot = json.loads(path.read_bytes()) if path.is_file() else {}
            if (
                not isinstance(snapshot, dict)
                or snapshot.get("features") != names
                or not isinstance(snapshot.get("documents"), dict)
            ):
                raise GenerationError(
                    "Run generate without --offline to export include-features "
                    f"for target {target.name}"
                )
        else:
            selection = ContractSelection(features=tuple(names))
            exported = export_contracts(app, selection=selection)
            text = _json({"features": names, "documents": dict(exported.documents)})
            contracts[path] = text
            snapshot = json.loads(text)
        result[target.name] = Contracts(documents=snapshot["documents"])
    return result


def _select_targets(
    config: Configuration, targets: tuple[str, ...]
) -> tuple[TargetConfig, ...]:
    selected = tuple(
        target for target in config.targets if not targets or target.name in targets
    )
    available = {target.name for target in config.targets}
    missing = set(targets) - available
    if missing:
        raise ConfigurationError(
            f"Unknown generation target: {', '.join(sorted(missing))}. "
            f"Available targets: {', '.join(sorted(available))}"
        )
    if not selected:
        raise ConfigurationError("No generation targets configured")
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
    require_regular_output(path)
    if not expected:
        return path.exists()
    return not path.is_file() or path.read_bytes() != expected.encode("utf-8")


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
                normalized.splitlines(keepends=True),
                desired.splitlines(keepends=True),
                fromfile=str(path),
                tofile=str(path),
            )
        )
    return "".join(parts)
