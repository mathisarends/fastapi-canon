from dataclasses import replace

from fastapi_canon.codegen import schema_name
from fastapi_canon.codegen.openapi import (
    ContractError,
    Reference,
    Union,
    enum_declarations,
)

from .ir import Contract, Operation


def with_enums(contract: Contract) -> Contract:
    declarations = {
        declaration.name: declaration.type for declaration in contract.declarations
    }
    operations: list[Operation] = []
    for operation in contract.operations:
        if isinstance(operation.event, Union) and operation.event.discriminator:
            name = schema_name(operation.operation_id) + "Event"
            if name in declarations:
                raise ContractError(f"Event alias name collision: {name}")
            declarations[name] = operation.event
            operation = replace(operation, event=Reference(name=name))
        operations.append(operation)
    return replace(
        contract,
        operations=tuple(operations),
        declarations=enum_declarations(declarations),
    )
