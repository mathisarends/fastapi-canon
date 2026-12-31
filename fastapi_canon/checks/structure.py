from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

from .boundaries import check_imports
from .handlers import check_handlers
from .inventory import Module, Problem
from .layout import check_layout, check_packages
from .options import THRESHOLDS, Threshold
from .policy import Ignore, Policy
from .registration import Registrations
from .rules import RULES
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
    source = SourceIndex.for_structure(policy.roots)
    modules = [Module(name, source, policy) for name in source.paths]
    active = {
        item for item in policy.ignore if any(_applies(item, code) for code in levels)
    }
    matched: set[Ignore] = set()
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
            if _applies(item, code)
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
    stale = tuple(item.reason for item in policy.ignore if item in active - matched)
    return Report(
        len(modules), tuple(sorted(findings)), tuple(sorted(incomplete)), stale
    )


def _problems(
    modules: list[Module], policy: Policy, levels: Mapping[str, Threshold]
) -> Iterator[Problem]:
    groups = {RULES[code].group for code in levels}
    if "layout" in groups or "architecture" in groups:
        yield from check_packages(modules, policy)
    if "architecture" in groups:
        yield from check_imports(modules)
    registrations = Registrations(levels)
    registrations_enabled = "composition" in groups or "errors/unused-error" in levels
    if registrations_enabled:
        for module in modules:
            registrations.collect(module)
        yield from registrations.incomplete
    for module in modules:
        declarations = tuple(module.declarations())
        if groups.intersection({"layout", "naming", "errors"}):
            yield from check_layout(module, declarations)
        if groups.intersection(
            {"routing", "injection", "redundancy", "errors", "naming"}
        ):
            yield from check_handlers(module, declarations)
        if registrations_enabled:
            yield from registrations.missing(module, declarations)


def _relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root, walk_up=True).as_posix()
    except ValueError:
        return path.as_posix()


def _applies(item: Ignore, code: str) -> bool:
    return code in item.rules or RULES[code].group in item.rules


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
