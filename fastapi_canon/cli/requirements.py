import sys
from collections.abc import Iterable, Sequence
from importlib.util import find_spec
from itertools import chain
from pathlib import Path

from fastapi_canon.checks import Component, read_components
from fastapi_canon.diagnostics import CheckIssue, CheckReport, CheckResult
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.targets import relative_location

_CHECK = "composition.installed"
_HINTS = {
    "Feature": (
        "Add it to features= of an Application, Worker or installed Bundle, or "
        "delete it."
    ),
    "Router": (
        "Pass it to routers= of an installed Feature or to include= of an installed "
        "router, or delete it."
    ),
}


def check_components(
    components: Iterable[object], packages: Sequence[str], *, target: str, root: Path
) -> CheckReport:
    installed = set(map(id, components))
    declared: dict[str, Component] = {}
    empty: list[str] = []
    for package in packages:
        components = read_components(package, _locations(package))
        declared.update((item.qualified_name, item) for item in components)
        if not components:
            empty.append(package)
    missing = [
        item for item in declared.values() if id(_loaded_value(item)) not in installed
    ]
    reachable = set(chain.from_iterable(item.uses for item in missing))
    issues = tuple(
        _issue(item, target=target, root=root)
        for item in missing
        if item.qualified_name not in reachable
    )
    if issues:
        return CheckReport(issues, (CheckResult(_CHECK, "failed"),))
    if empty:
        reason = f"no module-level Router or Feature in {', '.join(empty)}"
        return CheckReport((), (CheckResult(_CHECK, "skipped", reason),))
    return CheckReport((), (CheckResult(_CHECK, "passed"),))


def _locations(package: str) -> tuple[Path, ...]:
    try:
        spec = find_spec(package)
    except ModuleNotFoundError:
        spec = None
    if spec is None:
        raise ConfigurationError(
            f"Cannot find {package!r} from checks.composition.require-installed. "
            "Name an importable package such as 'app.features'."
        )
    if spec.submodule_search_locations is not None:
        return tuple(map(Path, spec.submodule_search_locations))
    return () if spec.origin is None else (Path(spec.origin),)


def _loaded_value(component: Component) -> object:
    module = sys.modules.get(component.module)
    return None if module is None else vars(module).get(component.name)


def _issue(component: Component, *, target: str, root: Path) -> CheckIssue:
    return CheckIssue(
        "canon.composition.E002",
        f"{component.kind} {component.name!r} in {component.module} is not installed "
        f"in {target}",
        _HINTS[component.kind],
        locations=(relative_location(component.path.resolve(), component.line, root),),
    )
