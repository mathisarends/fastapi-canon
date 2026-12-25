from typing import Annotated, Literal

import pytest
from pydantic import Field, TypeAdapter, ValidationError, create_model

from fastapi_canon.sse.codegen import generate_python
from tests.unit.sse.codegen.helpers import event_contract, load_models


@pytest.mark.parametrize(
    "alias", ["event-type", "eventType", "class", "list", "field_validator"]
)
def test_discriminator_uses_python_field_name_and_preserves_wire_alias(tmp_path, alias):
    first = create_model("First", kind=(Literal["first"], Field(alias=alias)))
    second = create_model("Second", kind=(Literal["second"], Field(alias=alias)))
    event = Annotated[first | second, Field(discriminator="kind")]
    files = generate_python(event_contract(event))
    with load_models(tmp_path, files) as models:
        adapter = TypeAdapter(models.EventsEvent)
        for value in ("first", "second"):
            parsed = adapter.validate_python({alias: value})
            assert parsed.model_dump(by_alias=True) == {alias: value}
        with pytest.raises(ValidationError):
            adapter.validate_python({alias: "unknown"})


def multiple_value_files(default):
    first = create_model("First", kind=(Literal["first", "second"], default))
    last = create_model("Last", kind=(Literal["last"], ...))
    event = Annotated[first | last, Field(discriminator="kind")]
    return generate_python(event_contract(event))


def parsed_kinds(models):
    adapter = TypeAdapter(models.EventsEvent)
    return [
        adapter.validate_python({"kind": value}).kind
        for value in ("first", "second", "last")
    ]


@pytest.mark.parametrize("default", [..., "second"], ids=["required", "optional"])
def test_multiple_discriminator_values_remain_literals(tmp_path, default):
    with load_models(tmp_path, multiple_value_files(default)) as models:
        kinds = models.EventsEventKind
        assert parsed_kinds(models) == [kinds.FIRST, kinds.SECOND, kinds.LAST]
        with pytest.raises(ValidationError):
            TypeAdapter(models.EventsEvent).validate_python({"kind": "unknown"})


def test_optional_discriminator_defaults_to_its_declared_value(tmp_path):
    with load_models(tmp_path, multiple_value_files("second")) as models:
        assert models.First().kind is models.EventsEventKind.SECOND
        assert models.First().model_dump(exclude_unset=True) == {}
