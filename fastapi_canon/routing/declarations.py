from collections.abc import Mapping, Sequence
from types import FunctionType

from fastapi_canon.error import AnyError, Error, ErrorConfigurationError
from fastapi_canon.error.validation import unique_instances
from fastapi_canon.errors import ConfigurationError


def normalize_raises(
    values: Sequence[AnyError],
    *,
    parameter: str,
) -> tuple[AnyError, ...]:
    raw_values: object = values
    if isinstance(raw_values, str) or not isinstance(raw_values, Sequence):
        msg = f"{parameter} must be a sequence of Error instances"
        raise ErrorConfigurationError(msg)
    return tuple(unique_instances(values, Error, parameter=parameter))


def reject_direct_options(
    operation: str, function: FunctionType, options: Mapping[str, object]
) -> None:
    given = [f"{name}=..." for name, value in options.items() if value != ()]
    if given:
        raise ConfigurationError(
            f"{operation}() takes options or a function, not both. "
            f"Use {operation}({', '.join(given)})({function.__name__})"
        )
