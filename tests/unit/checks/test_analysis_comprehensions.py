import json
from collections.abc import Callable
from pathlib import Path
from textwrap import dedent, indent
from typing import Any

import pytest

import fastapi_canon.cli as canon_cli

PRELUDE = """
from collections.abc import AsyncIterator
from fastapi_canon import Router, Error, Feature
raise RuntimeError('The source module must never be imported')

class Missing(Exception): pass
class IterationFailure(Exception): pass
class FilterFailure(Exception): pass

def require_item(item_id: int) -> int:
    if item_id < 0: raise Missing()
    return item_id

router = Router()
"""


@pytest.fixture
def analyze(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> Callable[..., tuple[int, dict[str, Any]]]:
    def run(body: str, *, mapping: str = "none") -> tuple[int, dict[str, Any]]:
        prelude = PRELUDE
        if mapping != "none":
            prelude = prelude.replace(
                "router = Router()",
                "missing = Error(error=Missing, status=404, code='missing', title='Missing')\n"
                "router = Router()\n"
                "feature = Feature(name='api', routers=[router], raises=[missing])",
            )
        if mapping == "declared":
            body = body.replace(
                "@router.get('/')", "@router.get('/', raises=[missing])"
            )
        (tmp_path / "api.py").write_text(
            dedent(prelude) + dedent(body), encoding="utf-8"
        )
        status = canon_cli.main(
            [
                "check",
                "errors",
                str(tmp_path),
                "--fail-on",
                "warning",
                "--require-complete",
                "--format",
                "json",
            ]
        )
        return status, json.loads(capsys.readouterr().out)["applications"][0]["report"]

    return run


@pytest.mark.parametrize(
    "expression",
    [
        "[require_item(item) for item in item_ids]",
        "{require_item(item) for item in item_ids}",
        "{item: require_item(item) for item in item_ids}",
        "{require_item(item): item for item in item_ids}",
    ],
)
@pytest.mark.parametrize(
    ("mapping", "expected_status", "codes"),
    [
        pytest.param("none", 1, ["CAN002"], id="none"),
        pytest.param("registered", 1, ["CAN001"], id="registered"),
        pytest.param("declared", 0, [], id="declared"),
    ],
)
def test_eager_forms_keep_mapping_and_declaration_diagnostics(
    analyze: Callable[..., tuple[int, dict[str, Any]]],
    expression: str,
    mapping: str,
    expected_status: int,
    codes: list[str],
) -> None:
    status, report = analyze(
        f"""
@router.get('/')
def endpoint(item_ids: list[int]):
    return {expression}
""",
        mapping=mapping,
    )
    (operation,) = report["operations"]
    assert operation["complete"]
    assert status == expected_status
    assert [
        (item["code"], item["trace"], item["path"].endswith("api.py"))
        for item in operation["diagnostics"]
    ] == [(code, ["api.endpoint", "api.require_item"], True) for code in codes]


def test_iterable_filters_and_results_keep_independent_traces(
    analyze: Callable[..., tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
def values(item: int) -> list[int]:
    if item < 0: raise IterationFailure()
    return [item]
def allowed(item: int) -> bool:
    if item < 0: raise FilterFailure()
    return True
@router.get('/')
def endpoint(item_ids: list[int]):
    return [require_item(value) for item in item_ids for value in values(item) if allowed(value)]
""")
    (operation,) = report["operations"]
    assert status == 1 and operation["complete"]
    assert [d["code"] for d in operation["diagnostics"]] == ["CAN002"] * 3
    assert {tuple(d["trace"]) for d in operation["diagnostics"]} == {
        ("api.endpoint", "api.values"),
        ("api.endpoint", "api.allowed"),
        ("api.endpoint", "api.require_item"),
    }


def test_async_eager_comprehension_follows_awaited_and_iterated_helpers(
    analyze: Callable[..., tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
async def values() -> AsyncIterator[int]:
    yield 1
    raise IterationFailure()
async def allowed(item: int) -> bool:
    if item < 0: raise FilterFailure()
    return True
async def required(item: int) -> int:
    if item < 0: raise Missing()
    return item
@router.get('/')
async def endpoint():
    return [await required(item) async for item in values() if await allowed(item)]
""")
    (operation,) = report["operations"]
    assert status == 1 and operation["complete"]
    assert [d["code"] for d in operation["diagnostics"]] == ["CAN002"] * 3
    assert {d["trace"][-1] for d in operation["diagnostics"]} == {
        "api.values",
        "api.allowed",
        "api.required",
    }


def test_surrounding_handler_catches_comprehension_errors(
    analyze: Callable[..., tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
@router.get('/')
def endpoint(item_ids: list[int]):
    try:
        return [require_item(item) for item in item_ids]
    except Missing:
        return []
""")
    (operation,) = report["operations"]
    assert status == 0 and operation["complete"]
    assert operation["diagnostics"] == []


def test_comprehension_targets_do_not_leak_into_outer_environment(
    analyze: Callable[..., tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
@router.get('/')
def endpoint(item_ids: list[int]):
    result = [item for require_item in item_ids for item in item_ids]
    return require_item(0)
""")
    (operation,) = report["operations"]
    (diagnostic,) = operation["diagnostics"]
    assert status == 1 and operation["complete"]
    assert diagnostic["code"] == "CAN002"
    assert diagnostic["trace"] == ["api.endpoint", "api.require_item"]


def test_comprehension_targets_shadow_global_callable_names(
    analyze: Callable[..., tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
@router.get('/')
def endpoint(callbacks: list, item_ids: list[int]):
    return [require_item(item) for require_item in callbacks for item in item_ids]
""")
    (operation,) = report["operations"]
    assert status == 1 and not operation["complete"]
    assert {d["code"] for d in operation["diagnostics"]} == {"CAN003"}


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            "events = items()\nasync for item in events:\n    total += item",
            id="local",
        ),
        pytest.param(
            "async with aclosing(items()) as events:\n"
            "    async for item in events:\n"
            "        total += item",
            id="aclosing",
        ),
    ],
)
@pytest.mark.parametrize("mapping", ["none", "registered"])
def test_handler_catches_stored_generator_errors_during_iteration(
    analyze: Callable[..., tuple[int, dict[str, Any]]], body: str, mapping: str
) -> None:
    status, report = analyze(
        f"""
from contextlib import aclosing
async def items() -> AsyncIterator[int]:
    raise Missing()
    yield 1
@router.get('/')
async def endpoint():
    total = 0
    try:
{indent(body, "        ")}
    except Missing:
        return 0
    return total
""",
        mapping=mapping,
    )
    (operation,) = report["operations"]
    assert status == 0 and operation["complete"]
    assert operation["diagnostics"] == []


def test_closing_preserves_deferred_errors_inside_the_generator(
    analyze: Callable[..., tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
import contextlib
async def later():
    raise Missing()
def items():
    yield later()
    raise IterationFailure()
@router.get('/')
def endpoint():
    try:
        with contextlib.closing(items()) as events:
            for item in events:
                pass
    except (IterationFailure, Missing):
        return 0
""")
    (operation,) = report["operations"]
    (gap,) = operation["diagnostics"]
    assert status == 1 and operation["complete"]
    assert gap["trace"] == ["api.endpoint", "api.items", "api.later"]


@pytest.mark.parametrize(
    "setup",
    [
        pytest.param("events = items()", id="created"),
        pytest.param(
            "pending = items()\nevents = pending\npending = other\n"
            "async for item in pending:\n    pass",
            id="rebound",
        ),
    ],
)
def test_handler_around_generator_creation_does_not_catch_later_iteration(
    analyze: Callable[..., tuple[int, dict[str, Any]]], setup: str
) -> None:
    status, report = analyze(f"""
async def items() -> AsyncIterator[int]:
    yield 1
    raise Missing()
@router.get('/')
async def endpoint(other: AsyncIterator[int]):
    try:
{indent(setup, "        ")}
    except Missing:
        return 0
    async for item in events:
        pass
""")
    (operation,) = report["operations"]
    (gap,) = operation["diagnostics"]
    assert status == 1 and operation["complete"]
    assert gap["code"] == "CAN002"
    assert gap["trace"] == ["api.endpoint", "api.items"]


def test_stored_generator_expression_escapes_bypass_creating_handlers(
    analyze: Callable[..., tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
def allowed(item: int) -> bool:
    raise FilterFailure()
@router.get('/')
def endpoint(item_ids: list[int]):
    try:
        pending = (require_item(item) for item in item_ids if allowed(item))
    except (Missing, FilterFailure):
        return []
    return list(pending)
""")
    (operation,) = report["operations"]
    assert status == 1 and operation["complete"]
    assert {tuple(d["trace"]) for d in operation["diagnostics"]} == {
        ("api.endpoint", "api.allowed"),
        ("api.endpoint", "api.require_item"),
    }


def test_generator_creation_evaluates_outermost_iterable_expression(
    analyze: Callable[..., tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
def values() -> list[int]:
    raise IterationFailure()
@router.get('/')
def endpoint():
    pending = (item for item in values())
    return 1
""")
    (operation,) = report["operations"]
    (gap,) = operation["diagnostics"]
    assert status == 1 and operation["complete"]
    assert gap["code"] == "CAN002"
    assert gap["trace"] == ["api.endpoint", "api.values"]


def test_explicit_iteration_follows_generator_expression_body(
    analyze: Callable[..., tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
@router.get('/')
def endpoint(item_ids: list[int]):
    for item in (require_item(value) for value in item_ids):
        pass
    return 1
""")
    (operation,) = report["operations"]
    (diagnostic,) = operation["diagnostics"]
    assert status == 1 and operation["complete"]
    assert diagnostic["code"] == "CAN002"
    assert diagnostic["trace"] == ["api.endpoint", "api.require_item"]


def test_custom_iteration_protocol_is_followed(
    analyze: Callable[..., tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
class Custom:
    def __iter__(self):
        raise Missing()
        yield 1
@router.get('/')
def endpoint(source: Custom):
    return [item for item in source]
""")
    (operation,) = report["operations"]
    (diagnostic,) = operation["diagnostics"]
    assert status == 1 and operation["complete"]
    assert diagnostic["trace"] == ["api.endpoint", "api.Custom.__iter__"]


@pytest.mark.parametrize(
    "body",
    [
        "return [required(item) for item in item_ids]",
        "pending = (await required(item) for item in item_ids)",
    ],
)
def test_deferred_coroutines_report_their_escapes(
    analyze: Callable[..., tuple[int, dict[str, Any]]], body: str
) -> None:
    status, report = analyze(f"""
async def required(item: int) -> int:
    raise Missing()
@router.get('/')
async def endpoint(item_ids: list[int]):
    try:
        {body}
    except Missing:
        return []
""")
    (operation,) = report["operations"]
    (diagnostic,) = operation["diagnostics"]
    assert status == 1 and operation["complete"]
    assert diagnostic["trace"] == ["api.endpoint", "api.required"]


def test_later_target_is_lexically_local_in_earlier_filter(
    analyze: Callable[..., tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
@router.get('/')
def endpoint(callbacks: list, item_ids: list[int]):
    return [item for item in item_ids if require_item(item) for require_item in callbacks]
""")
    (operation,) = report["operations"]
    assert status == 1 and not operation["complete"]
    assert {d["code"] for d in operation["diagnostics"]} == {"CAN003"}


def test_first_iterable_uses_outer_binding_before_target_shadowing(
    analyze: Callable[..., tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
def values() -> list[int]:
    raise Missing()
@router.get('/')
def endpoint():
    return [values for values in values()]
""")
    (operation,) = report["operations"]
    (diagnostic,) = operation["diagnostics"]
    assert status == 1 and operation["complete"]
    assert diagnostic["code"] == "CAN002"
    assert diagnostic["trace"] == ["api.endpoint", "api.values"]


def test_nested_eager_result_comprehension_follows_inner_body(
    analyze: Callable[..., tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
@router.get('/')
def endpoint(groups: list[list[int]]):
    return [[require_item(item) for item in group] for group in groups]
""")
    (operation,) = report["operations"]
    (diagnostic,) = operation["diagnostics"]
    assert status == 1 and operation["complete"]
    assert diagnostic["code"] == "CAN002"
    assert diagnostic["trace"] == ["api.endpoint", "api.require_item"]


def test_library_async_iteration_is_complete(
    analyze: Callable[..., tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
@router.get('/')
async def endpoint(source: AsyncIterator[int]):
    return [item async for item in source]
""")
    (operation,) = report["operations"]
    assert status == 0 and operation["complete"]


def test_named_expression_follows_its_value(
    analyze: Callable[..., tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
@router.get('/')
def endpoint(item_ids: list[int]):
    return [(seen := require_item(item)) for item in item_ids]
""")
    (operation,) = report["operations"]
    assert status == 1 and operation["complete"]
    assert [d["code"] for d in operation["diagnostics"]] == ["CAN002"]


def test_dict_comprehension_follows_both_key_and_value_expressions(
    analyze: Callable[..., tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
def key(item: int) -> int:
    if item < 0: raise Missing()
    return item
def value(item: int) -> int:
    if item < 0: raise FilterFailure()
    return item
@router.get('/')
def endpoint(item_ids: list[int]):
    return {key(item): value(item) for item in item_ids}
""")
    (operation,) = report["operations"]
    assert status == 1 and operation["complete"]
    assert [d["code"] for d in operation["diagnostics"]] == ["CAN002", "CAN002"]
    assert {d["trace"][-1] for d in operation["diagnostics"]} == {
        "api.key",
        "api.value",
    }


def test_destructured_comprehension_targets_are_local(
    analyze: Callable[..., tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
@router.get('/')
def endpoint(pairs: list[tuple[int, int]]):
    return [require_item(item) for item, other in pairs]
""")
    (operation,) = report["operations"]
    (diagnostic,) = operation["diagnostics"]
    assert status == 1 and operation["complete"]
    assert diagnostic["code"] == "CAN002"
    assert diagnostic["trace"] == ["api.endpoint", "api.require_item"]


def test_attribute_comprehension_targets_are_harmless(
    analyze: Callable[..., tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
class Box:
    value: int
@router.get('/')
def endpoint(box: Box, item_ids: list[int]):
    return [1 for box.value in item_ids]
""")
    (operation,) = report["operations"]
    assert status == 0 and operation["complete"]


@pytest.mark.parametrize(
    ("parameter", "body"),
    [
        ("items: list[Item]", "return [item.validate() for item in items]"),
        (
            "items: list[Item] | None",
            "return [item.validate() for item in items or []]",
        ),
        ("store: Store", "for item in await store.items():\n        item.validate()"),
        ("index: dict[Item, int]", "for item in index:\n        item.validate()"),
    ],
    ids=["list", "optional-list", "awaited-tuple", "mapping-keys"],
)
def test_annotated_element_types_resolve_method_dispatch(
    analyze: Callable[..., tuple[int, dict[str, Any]]], parameter: str, body: str
) -> None:
    _, report = analyze(f"""
class Item:
    def validate(self) -> int:
        raise Missing()

class Store:
    async def items(self) -> tuple[Item, ...]:
        return ()

@router.get('/')
async def endpoint({parameter}):
    {body}
""")
    (operation,) = report["operations"]
    [finding] = operation["diagnostics"]
    assert finding["code"] == "CAN002"
    assert finding["trace"][-1] == "api.Item.validate"
    assert operation["complete"]


def test_heterogeneous_tuple_elements_stay_incomplete(
    analyze: Callable[..., tuple[int, dict[str, Any]]],
) -> None:
    status, report = analyze("""
class Item:
    def validate(self) -> int:
        raise Missing()
class Other:
    def validate(self) -> int:
        return 0
@router.get('/')
def endpoint(items: tuple[Item, Other]):
    return [item.validate() for item in items]
""")
    (operation,) = report["operations"]
    assert status == 1 and not operation["complete"]
    assert {d["code"] for d in operation["diagnostics"]} == {"CAN003"}
