import ast
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

from .boundaries import check_imports
from .handlers import check_handlers, check_mounted_handlers
from .inventory import Module, ModuleResults, Problem
from .layout import check_layout, check_packages
from .namespaces import check_mapping_namespaces
from .options import THRESHOLDS, Threshold
from .policy import FileIgnore, Policy
from .presets import check_error_presets
from .redundancy import check_routers
from .registration import Registrations
from .rules import RULES
from .scan import retained_result
from .source import SourceIndex


@dataclass(frozen=True, slots=True, order=True)
class Finding:
    path: str
    line: int
    code: str
    severity: str
    message: str


@dataclass(frozen=True, slots=True)
class Report:
    modules: int
    diagnostics: tuple[Finding, ...]
    incomplete: tuple[Finding, ...]
    stale: tuple[str, ...]

    def status(self, threshold: Threshold, *, complete: bool) -> int:
        selected = THRESHOLDS[: THRESHOLDS.index(threshold) + 1]
        failed = any(item.severity in selected for item in self.diagnostics)
        return int(
            bool(
                failed
                or self.stale
                or (complete and (self.incomplete or not self.modules))
            )
        )


def analyze_structure(
    policy: Policy, levels: Mapping[str, Threshold], root: Path
) -> Report:
    if not levels:
        return Report(0, (), (), ())
    source = SourceIndex.for_structure(policy.roots, policy.references)
    names = [name for name in source.paths if not source.referenced(name)]
    policy.validate_features(names)
    context = dict(source.paths), policy
    results = retained_result(("structure", policy.roots), context, ModuleResults)
    if results is None:
        results = ModuleResults()
    modules = [Module(name, source, policy, results) for name in names]
    active = {
        item for item in policy.per_file_ignores if not item.rules.isdisjoint(levels)
    }
    matched: set[FileIgnore] = set()
    findings: set[Finding] = set()
    incomplete: set[Finding] = set()
    for problem in _problems(modules, policy, levels):
        code = problem.code
        path = _relative(problem.path, root)
        if code == "incomplete":
            incomplete.add(Finding(path, problem.line, code, "note", problem.message))
            continue
        if code not in levels:
            continue
        ignored = {
            item
            for item in active
            if code in item.rules
            and any(
                _matches(pattern.split("/"), path.split("/")) for pattern in item.paths
            )
        }
        if ignored:
            matched.update(ignored)
        else:
            findings.add(
                Finding(path, problem.line, code, levels[code], problem.message)
            )
    stale = tuple(
        item.reason for item in policy.per_file_ignores if item in active - matched
    )
    return Report(
        len(modules), tuple(sorted(findings)), tuple(sorted(incomplete)), stale
    )


def _problems(
    modules: list[Module], policy: Policy, levels: Mapping[str, Threshold]
) -> Iterator[Problem]:
    groups = {RULES[code].group for code in levels}
    if groups.intersection({"layout", "architecture"}):
        yield from check_packages(modules, policy)
    if "architecture" in groups:
        yield from check_imports(modules)
    if "errors/mapping-namespace" in levels:
        yield from check_mapping_namespaces(modules)
    if "redundancy" in groups:
        yield from check_routers(modules)
        for module in modules:
            yield from check_mounted_handlers(module)
    if "composition" in groups or "errors/unused-error" in levels:
        registrations = Registrations(levels)
        registrations.collect(modules)
        yield from registrations.incomplete
        for module in modules:
            yield from registrations.missing(module)
    for check in _module_checks(groups, levels):
        for module in modules:
            yield from module.reuse(check)


def _module_checks(
    groups: Collection[str], levels: Collection[str]
) -> Iterator[Callable[[Module], Iterator[Problem]]]:
    if "errors/prefer-error-preset" in levels:
        yield check_error_presets
    if "settings/prefer-canon-settings" in levels:
        yield _check_settings
    if not {"layout", "naming", "errors"}.isdisjoint(groups):
        yield check_layout
    if not {"routing", "injection", "redundancy", "errors", "naming"}.isdisjoint(
        groups
    ):
        yield check_handlers


def _check_settings(module: Module) -> Iterator[Problem]:
    rule = RULES["settings/prefer-canon-settings"]
    for node in module.body:
        if isinstance(node, ast.ClassDef) and any(
            module.resolve(base)
            in {"pydantic_settings.BaseSettings", "pydantic_settings.main.BaseSettings"}
            for base in node.bases
        ):
            yield module.problem(rule.code, node.lineno, rule.repair)


def _relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root, walk_up=True).as_posix()
    except ValueError:
        return path.as_posix()


def _matches(pattern: list[str], parts: list[str]) -> bool:
    if not pattern:
        return not parts
    if pattern[0] == "**":
        return any(
            _matches(pattern[1:], parts[index:]) for index in range(len(parts) + 1)
        )
    return bool(
        parts and fnmatchcase(parts[0], pattern[0]) and _matches(pattern[1:], parts[1:])
    )
