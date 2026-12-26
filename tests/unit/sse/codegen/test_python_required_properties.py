import pytest
from pydantic import TypeAdapter, ValidationError

from fastapi_canon.sse.codegen import generate_python
from tests.unit.sse.codegen.helpers import load_models, schema_contract


@pytest.mark.parametrize("policy", ["omitted", True, {"type": "string"}])
@pytest.mark.parametrize("mixed", [False, True])
def test_required_undeclared_keys_validate_with_the_additional_value_type(
    tmp_path, policy, mixed
):
    schema = {"type": "object", "required": ["name"]}
    if mixed:
        schema["properties"] = {"count": {"type": "integer"}}
    if policy != "omitted":
        schema["additionalProperties"] = policy
    with load_models(tmp_path, generate_python(schema_contract(schema))) as models:
        adapter = TypeAdapter(models.EventsEvent)
        assert adapter.validate_python({"name": "ok"}).name == "ok"
        with pytest.raises(ValidationError):
            adapter.validate_python({"count": 1} if mixed else {})
        if isinstance(policy, dict):
            for invalid in (
                {"name": 123},
                {"name": None},
                {"name": "ok", "extra": 123},
            ):
                with pytest.raises(ValidationError):
                    adapter.validate_python(invalid)
        else:
            for value in (None, 123, {"nested": [True]}):
                assert adapter.validate_python({"name": value}).name == value


@pytest.mark.parametrize(
    "schema",
    [
        pytest.param({"type": "object"}, id="default-properties"),
        pytest.param(
            {"type": "object", "additionalProperties": True}, id="any-properties"
        ),
        pytest.param(
            {"type": "object", "additionalProperties": {"type": "string"}},
            id="string-properties",
        ),
    ],
)
def test_maps_without_required_keys_still_allow_empty_objects(tmp_path, schema):
    with load_models(tmp_path, generate_python(schema_contract(schema))) as models:
        assert TypeAdapter(models.EventsEvent).validate_python({}) == {}


def test_a_null_default_does_not_make_a_field_nullable(tmp_path):
    schema = {"type": "object", "properties": {"n": {"type": "integer"}}}
    schema["properties"]["n"]["default"] = None
    with load_models(tmp_path, generate_python(schema_contract(schema))) as models:
        omitted = models.EventsEvent()
        assert omitted.n is None
        assert omitted.model_dump(exclude_unset=True) == {}
        with pytest.raises(ValidationError, match="may be omitted but cannot be null"):
            models.EventsEvent(n=None)


def test_combined_schemas_keep_the_declared_default(tmp_path):
    parts = [{"type": "integer", "default": 3}, {"type": "integer"}]
    schema = {
        "allOf": [{"type": "object", "properties": {"n": part}} for part in parts]
    }
    with load_models(tmp_path, generate_python(schema_contract(schema))) as models:
        assert models.EventsEvent().n == 3
