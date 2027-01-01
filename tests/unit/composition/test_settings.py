from dataclasses import dataclass
from typing import Any, ClassVar

import pytest
from fastapi import FastAPI
from sqlalchemy import MetaData, Table

from fastapi_canon import Application, Background, ErrorOptions, Feature
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.base import Integration, IntegrationPart
from fastapi_canon.integrations.database import Database, Tables
from fastapi_canon.integrations.logging import AccessLog, Logging
from fastapi_canon.integrations.mcp import Mcp
from fastapi_canon.integrations.opentelemetry import Instrumentation, Telemetry
from fastapi_canon.integrations.webrtc import WebRTC


class Service:
    async def execute(self) -> None:
        pass


class Audit(Integration):
    pass


@dataclass(frozen=True, slots=True)
class AuditLog:
    integration: ClassVar[type[Integration]] = Audit


def test_feature_copies_its_contributions() -> None:
    table = Tables(Table("orders", MetaData()))
    spec = Instrumentation(Service)
    parts: list[IntegrationPart] = [table, spec]
    feature = Feature(name="orders", integrations=parts)
    parts.clear()
    assert feature.integrations == (table, spec)


def test_integrations_preserve_declaration_order() -> None:
    configured = [Audit(), WebRTC(), Mcp(), Telemetry.disabled(), Database.for_test()]
    expected = tuple(configured)
    composition = Application(integrations=configured)
    configured.clear()
    assert composition.integrations == expected


def test_for_test_inherits_or_replaces_the_whole_list() -> None:
    tables = Tables(Table("orders", MetaData()))
    feature = Feature(
        name="orders",
        integrations=[tables, Instrumentation(Service), AuditLog()],
    )
    production = Application(
        features=[feature],
        integrations=[Database(url="sqlite://"), Telemetry.disabled(), Audit()],
    )
    database = Database.for_test()
    inherited = production.for_test(features=["orders"])
    selected = production.for_test(features=["orders"], integrations=[database])
    empty = production.for_test(features=["orders"], integrations=[])

    assert inherited.integrations == production.integrations
    assert inherited.features == (feature,)
    assert selected.integrations == (database,)
    assert selected.features[0].integrations == (tables,)
    assert empty.integrations == ()
    assert empty.features[0].integrations == ()
    assert len(production.integrations) == 3


def test_access_logging_cannot_be_installed_twice() -> None:
    with pytest.raises(FeatureConfigurationError, match="Remove AccessLog"):
        Application(name="orders", integrations=[Logging(), AccessLog()])


def test_feature_does_not_activate_its_integration() -> None:
    feature = Feature(name="orders", integrations=[AuditLog()])
    app = Application(features=[feature])
    assert app.integrations == ()
    with pytest.raises(FeatureConfigurationError, match="Add Audit"):
        app.build()


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        pytest.param(
            "raises", ErrorOptions(), "raises must be a sequence", id="error-options"
        ),
        pytest.param("integrations", [Service()], "integration part", id="no-owner"),
        pytest.param("integrations", [Mcp()], "integration part", id="app-mcp"),
    ],
)
def test_feature_rejects_misplaced_declarations(
    name: str, value: Any, message: str
) -> None:
    with pytest.raises(
        FeatureConfigurationError, match=f"feature 'orders' .*{message}"
    ):
        Feature(name="orders", **{name: value})


def test_composition_rejects_a_bare_background_group() -> None:
    with pytest.raises(
        FeatureConfigurationError, match="background must be a sequence of Background"
    ):
        Application(background=Background())  # type: ignore[arg-type]  # invalid input under test


def test_each_feature_entry_is_registered_once() -> None:
    part = AuditLog()
    with pytest.raises(FeatureConfigurationError, match="duplicates"):
        Feature(name="orders", integrations=[part, part])


@pytest.mark.parametrize(
    "tables",
    [
        pytest.param([Table("orders", MetaData())] * 2, id="repeated"),
        pytest.param([Service], id="unmapped"),
    ],
)
def test_invalid_tables_fail_the_composition_check(tables: list[Any]) -> None:
    composition = Application(
        features=[Feature(name="orders", integrations=[Tables(*tables)])],
        integrations=[Database.for_test()],
    )
    with pytest.raises(FeatureConfigurationError, match="feature 'orders' tables"):
        composition.build(FastAPI())


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        pytest.param(
            "integrations", [Service()], "Integration instance", id="no-owner"
        ),
        pytest.param(
            "integrations",
            [Instrumentation(Service)],
            "Integration instance",
            id="part",
        ),
        pytest.param(
            "integrations",
            [Telemetry(), Telemetry.disabled()],
            "Telemetry again",
            id="built-in",
        ),
        pytest.param("integrations", [Audit(), Audit()], "Audit again", id="repeated"),
    ],
)
def test_application_rejects_misplaced_settings(
    name: str, value: Any, message: str
) -> None:
    with pytest.raises(FeatureConfigurationError, match=message):
        Application(**{name: value})


@pytest.mark.parametrize("name", ["databse", "prefix"])
def test_for_test_rejects_unknown_settings(name: str) -> None:
    production = Application(features=[Feature(name="orders")])
    options: dict[str, Any] = {name: None}
    with pytest.raises(TypeError, match=rf"for_test\(\) got .*'{name}'"):
        production.for_test(features=["orders"], **options)


def test_constructors_reject_unknown_settings() -> None:
    options: dict[str, Any] = {"table": []}
    with pytest.raises(TypeError, match="unexpected keyword argument 'table'"):
        Feature(name="orders", **options)
    with pytest.raises(TypeError, match="unexpected keyword argument 'table'"):
        Application(**options)


def test_missing_configuration_names_both_settings() -> None:
    feature = Feature(name="orders", integrations=[Tables(Table("orders", MetaData()))])
    with pytest.raises(
        FeatureConfigurationError, match=r"'orders' declares Tables[\s\S]*Add Database"
    ):
        Application(features=[feature]).build(FastAPI())
