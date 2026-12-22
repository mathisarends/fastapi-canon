from typing import Any

import pytest
from sqlalchemy import MetaData, Table

from fastapi_canon import Composition, Feature
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import Integration
from fastapi_canon.integrations import AppIntegrations, FeatureIntegrations
from fastapi_canon.integrations.database import Database
from fastapi_canon.integrations.mcp import Mcp
from fastapi_canon.integrations.opentelemetry import Instrumentation, Telemetry
from fastapi_canon.integrations.webrtc import WebRTC


class Service:
    async def execute(self) -> None:
        pass


def test_feature_copies_inputs_and_for_test_retains_only_enabled_parts() -> None:
    table = Table("orders", MetaData())
    tables = [table]
    port = Instrumentation(port=Service)
    ports = [port]
    settings = FeatureIntegrations(tables=tables, instrumentation=ports)
    tables.clear()
    ports.clear()
    feature = Feature(name="orders", integrations=settings)
    production = Composition(
        features=[feature],
        integrations=AppIntegrations(
            database=Database.for_test(), telemetry=Telemetry()
        ),
    )

    test = production.for_test(
        features=["orders"],
        integrations=AppIntegrations(telemetry=Telemetry.disabled()),
    )

    assert settings.tables == (table,)
    assert settings.instrumentation == (port,)
    assert test.all_features[0].integrations.parts == (port,)
    assert len(feature.integrations.parts) == 2


def test_configured_services_have_a_stable_order_and_copy_custom_entries() -> None:
    database = Database.for_test()
    telemetry = Telemetry.disabled()
    mcp = Mcp()
    webrtc = WebRTC()
    other = Integration()
    custom = [other]
    options = AppIntegrations(
        custom=custom, webrtc=webrtc, mcp=mcp, telemetry=telemetry, database=database
    )
    custom.clear()

    assert options.enabled == (database, telemetry, mcp, webrtc, other)


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        pytest.param("tables", Service, "sequence", id="missing-list"),
        pytest.param("instrumentation", [Service], "Instrumentation", id="bare-port"),
        pytest.param("mcp", [Mcp()], "Mount", id="app-mcp"),
        pytest.param("webrtc", [WebRTC()], "Session", id="app-webrtc"),
        pytest.param("custom", [Service()], "integration part", id="missing-owner"),
    ],
)
def test_feature_rejects_misplaced_declarations(
    name: str, value: Any, message: str
) -> None:
    with pytest.raises(FeatureConfigurationError, match=message):
        FeatureIntegrations(**{name: value})


def test_each_feature_entry_is_registered_once() -> None:
    item = Instrumentation(port=Service)
    with pytest.raises(FeatureConfigurationError, match="duplicates"):
        FeatureIntegrations(instrumentation=[item], custom=[item])


def test_table_keys_are_unique_within_the_feature() -> None:
    with pytest.raises(FeatureConfigurationError, match="each table once"):
        FeatureIntegrations(
            tables=[Table("orders", MetaData()), Table("orders", MetaData())]
        )


@pytest.mark.parametrize(
    ("name", "value"),
    [
        pytest.param("database", Telemetry(), id="database"),
        pytest.param("telemetry", Mcp(), id="telemetry"),
        pytest.param("mcp", WebRTC(), id="mcp"),
        pytest.param("webrtc", Telemetry(), id="webrtc"),
        pytest.param("custom", [Service()], id="custom"),
    ],
)
def test_application_rejects_misplaced_settings(name: str, value: Any) -> None:
    with pytest.raises(FeatureConfigurationError, match=name):
        AppIntegrations(**{name: value})


def test_composition_rejects_the_old_list_syntax() -> None:
    with pytest.raises(FeatureConfigurationError, match="AppIntegrations"):
        Composition(integrations=[Telemetry()])  # type: ignore[arg-type]  # Old API under test.
