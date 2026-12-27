from fastapi_canon.integrations import Logging

logs = Logging(
    packages=["examples.logging_workspace.pricing"],
    include_extra=["items"],
)
