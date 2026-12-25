from dataclasses import dataclass
from typing import Any, ClassVar

import pytest
from fastapi import FastAPI
from sqlalchemy import MetaData, Table

from fastapi_canon import BackgroundOptions, Composition, ErrorOptions, Feature
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import Integration
from fastapi_canon.integrations.database import Database
from fastapi_canon.integrations.mcp import Mcp
from fastapi_canon.integrations.opentelemetry import Instrumentation, Telemetry
from fastapi_canon.integrations.webrtc import WebRTC


class Service:
    async def execute(self) -> None:
        pass


class Audit(Integration):
    auto_enable: ClassVar[bool] = True


@dataclass(frozen=True, slots=True)
class AuditLog:
    integration: ClassVar[type[Integration]] = Audit


def test_feature_copies_its_settings() -> None:
    table = Table("orders", MetaData())
    tables = [table]
    ports: list[type | Instrumentation] = [Service]
    feature = Feature(name="orders", tables=tables, instrumentation=ports)
    tables.clear()
    ports.clear()

    assert feature.tables == (table,)
    assert feature.instrumentation == (Service,)
    assert len(feature.all_integrations) == 2


def test_configured_services_have_a_stable_order_and_copy_custom_entries() -> None:
    database = Database.for_test()
    telemetry = Telemetry.disabled()
    mcp = Mcp()
    webrtc = WebRTC()
    other = Integration()
    custom = [other]
    composition = Composition(
        integrations=custom,
        webrtc=webrtc,
        mcp=mcp,
        telemetry=telemetry,
        database=database,
    )
    custom.clear()

    assert composition.integrations == (other,)
    assert composition.all_integrations == (database, telemetry, mcp, webrtc, other)


def test_for_test_replaces_named_settings_and_inherits_the_rest() -> None:
    telemetry = Telemetry.disabled()
    audit = Audit()
    feature = Feature(
        name="orders",
        tables=[Table("orders", MetaData())],
        instrumentation=[Service],
        integrations=[AuditLog()],
    )
    production = Composition(
        features=[feature],
        database=Database(url="sqlite://"),
        telemetry=telemetry,
        integrations=[audit],
    )
    database = Database.for_test()

    test = production.for_test(features=["orders"], database=database)

    assert test.all_integrations == (database, telemetry, audit)
    assert test.all_features == (feature,)


def test_for_test_disables_settings_passed_as_none_or_empty() -> None:
    feature = Feature(
        name="orders",
        tables=[Table("orders", MetaData())],
        instrumentation=[Service],
        integrations=[AuditLog()],
    )
    production = Composition(
        features=[feature],
        database=Database.for_test(),
        telemetry=Telemetry.disabled(),
        integrations=[Audit()],
    )

    test = production.for_test(features=["orders"], database=None, integrations=[])

    assert test.all_integrations == (production.telemetry,)
    assert test.all_features[0].tables == ()
    assert test.all_features[0].integrations == ()
    assert test.all_features[0].instrumentation == (Service,)


def test_for_test_shares_an_automatic_integration_with_its_source() -> None:
    production = Composition(
        features=[Feature(name="orders", integrations=[AuditLog()])]
    )

    test = production.for_test(features=["orders"])

    assert test.integrations[0] is production.integrations[0]


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        pytest.param(
            "jobs",
            BackgroundOptions(),
            "jobs must be a sequence of Background",
            id="job-options",
        ),
        pytest.param(
            "raises", ErrorOptions(), "raises must be a sequence", id="error-options"
        ),
        pytest.param(
            "mcp_mounts",
            Mcp(),
            "mcp_mounts must be a sequence of McpMount",
            id="mcp-options",
        ),
        pytest.param("tables", Service, "tables must be a sequence", id="bare-table"),
        pytest.param("instrumentation", [Service()], "must be a class", id="instance"),
        pytest.param(
            "mcp_mounts", [Mcp()], r"mcp_mounts\[0\] expects a McpMount", id="app-mcp"
        ),
        pytest.param("integrations", [Service()], "integration part", id="no-owner"),
        pytest.param(
            "integrations",
            [Instrumentation(Service)],
            "belongs in instrumentation=",
            id="built-in",
        ),
    ],
)
def test_feature_rejects_misplaced_declarations(
    name: str, value: Any, message: str
) -> None:
    with pytest.raises(
        FeatureConfigurationError, match=f"feature 'orders' .*{message}"
    ):
        Feature(name="orders", **{name: value})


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
    composition = Composition(
        features=[Feature(name="orders", tables=tables)], database=Database.for_test()
    )
    with pytest.raises(FeatureConfigurationError, match="feature 'orders' tables"):
        composition.build(FastAPI())


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        pytest.param("database", Telemetry(), "database cannot be", id="database"),
        pytest.param("telemetry", Mcp(), "telemetry cannot be", id="telemetry"),
        pytest.param("mcp", WebRTC(), "mcp cannot be", id="mcp"),
        pytest.param("webrtc", Telemetry(), "webrtc cannot be", id="webrtc"),
        pytest.param("integrations", [Service()], "Integration instance", id="custom"),
        pytest.param(
            "integrations", [Telemetry()], "belongs in telemetry=", id="built-in"
        ),
        pytest.param("integrations", [Audit(), Audit()], "Audit again", id="repeated"),
    ],
)
def test_application_rejects_misplaced_settings(
    name: str, value: Any, message: str
) -> None:
    with pytest.raises(FeatureConfigurationError, match=message):
        Composition(**{name: value})


@pytest.mark.parametrize("name", ["databse", "prefix"])
def test_for_test_rejects_unknown_settings(name: str) -> None:
    production = Composition(features=[Feature(name="orders")])
    options: dict[str, Any] = {name: None}
    with pytest.raises(TypeError, match=rf"for_test\(\) got .*'{name}'"):
        production.for_test(features=["orders"], **options)


def test_constructors_reject_unknown_settings() -> None:
    options: dict[str, Any] = {"table": []}
    with pytest.raises(TypeError, match="unexpected keyword argument 'table'"):
        Feature(name="orders", **options)
    with pytest.raises(TypeError, match="unexpected keyword argument 'table'"):
        Composition(**options)


def test_missing_configuration_names_both_settings() -> None:
    feature = Feature(name="orders", tables=[Table("orders", MetaData())])
    with pytest.raises(
        FeatureConfigurationError, match=r"'orders' declares tables=[\s\S]*database="
    ):
        Composition(features=[feature]).build(FastAPI())
