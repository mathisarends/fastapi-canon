import pytest
from fastapi import FastAPI

from fastapi_canon import Application
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integrations.opentelemetry import OperationSpans, Telemetry


def test_telemetry_rejects_invalid_operation_spans() -> None:
    with pytest.raises(FeatureConfigurationError, match="operation_spans"):
        Telemetry(operation_spans=1)  # type: ignore[arg-type]  # Invalid switch under test.


@pytest.mark.parametrize("name", ["fastapi", "jobs", "mcp"])
def test_operation_spans_reject_non_boolean_flags(name: str) -> None:
    with pytest.raises(FeatureConfigurationError, match=rf"OperationSpans\.{name}"):
        OperationSpans(**{name: "false"})  # type: ignore[arg-type]  # Invalid flag under test.


def test_telemetry_requires_native_fastapi_support(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = FastAPI()
    monkeypatch.delattr(app, "_telemetry")
    with pytest.raises(FeatureConfigurationError, match=r"FastAPI >=0\.165"):
        Application(integrations=[Telemetry()]).build(app)


def test_telemetry_rejects_changed_native_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = FastAPI()
    monkeypatch.setattr(app, "_telemetry", {})
    with pytest.raises(FeatureConfigurationError, match="fields changed"):
        Application(integrations=[Telemetry()]).build(app)
