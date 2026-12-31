from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from copy import copy
from dataclasses import dataclass, replace
from functools import cached_property, partial
from itertools import chain

from dishka import AsyncContainer, make_async_container
from fastapi import APIRouter, FastAPI
from starlette.datastructures import State
from starlette.types import ExceptionHandler

from fastapi_canon.diagnostics import (
    CheckIssue,
    CheckReport,
    CheckResult,
    CompositionInfo,
    qualified_name,
)
from fastapi_canon.error.registry import ErrorRegistry
from fastapi_canon.errors import (
    CanonStateError,
    ConfigurationError,
    FeatureConfigurationError,
)
from fastapi_canon.integrations.base import (
    CheckLog,
    Installer,
    Integration,
    IntegrationContext,
    IntegrationError,
)

from .bindings import (
    ENDPOINT_DEPENDENCIES,
    Availability,
    check_http_dependencies,
    check_lifespan_dependencies,
    check_middleware_dependencies,
    check_process_lifespans,
    uses_external_container,
)
from .configuration import (
    CompositionConfig,
    background_run,
    composition_routers,
    owned_routers,
    require_enabled_integrations,
)
from .credentials import validate_credentials
from .gate_security import validate_gate_security
from .integration_routes import (
    GateTypes,
    check_integration_routes,
    check_native_sockets,
    declares_native_sockets,
    gate_types,
    reject_unmatched_gates,
    root_router,
    skipped_provider_checks,
)
from .providers import (
    integration_parts,
    prepare_container,
)
from .responses import (
    broad_error_issues,
    flatten_handlers,
    prepare_registry,
    validate_error_installation,
    validate_handlers,
)
from .routes import (
    ValidatedSchema,
    WebSocketPathError,
    check_http_paths,
    check_operation_ids,
    describe_features,
    prepare_feature_routers,
    unmet_prerequisites,
    validated_schema,
)
from .settings import configured_logging

type _ValidateJobs = Callable[[AsyncContainer | None], None]


@dataclass(frozen=True, slots=True)
class Preparation:
    report: CheckReport
    routers: tuple[APIRouter, ...]
    registry: ErrorRegistry | None
    container: AsyncContainer | None
    description: CompositionInfo | None
    missing_dependency: ModuleNotFoundError | None
    installers: tuple[Installer, ...]
    schema: ValidatedSchema | None
    handlers: tuple[tuple[type[Exception], ExceptionHandler], ...]
    gate_types: GateTypes


def prepare_composition(
    app: FastAPI,
    composition: CompositionConfig,
    *,
    validate_jobs: _ValidateJobs | None = None,
) -> Preparation:
    return _CheckComposition(app, composition, validate_jobs=validate_jobs)()


def prepare_standalone_container(composition: CompositionConfig) -> AsyncContainer:
    check = _CheckComposition(None, composition)
    prepared = check.process() if composition.is_worker else check.provider_graph()
    if prepared.missing_dependency is not None:
        raise prepared.missing_dependency
    raise_check_errors(prepared.report)
    return prepared.container or make_async_container()


def check_process(composition: CompositionConfig) -> CheckReport:
    return _CheckComposition(None, composition).process().report


def validate_runtime_options(
    app: FastAPI | None, composition: CompositionConfig
) -> None:
    if app is not None and app.middleware_stack is not None:
        raise FeatureConfigurationError("install features before the app starts")
    if app is not None and app.openapi_schema is not None:
        raise FeatureConfigurationError(
            "install features before generating or caching OpenAPI"
        )
    require_enabled_integrations(composition)


def raise_check_errors(report: CheckReport) -> None:
    if report.has_errors:
        raise FeatureConfigurationError(
            "\n".join(
                f"{issue.code}: {issue.message}\nHint: {issue.hint}"
                for issue in report.issues
                if issue.severity == "error"
            )
        )


@dataclass(frozen=True, slots=True)
class _CheckStep:
    name: str
    action: Callable[[], None]
    prerequisites: tuple[str, ...] = ()
    code: str = ""
    hint: str = ""
    enabled: Callable[[], bool] = lambda: True


class _CheckComposition:
    def __init__(
        self,
        app: FastAPI | None,
        composition: CompositionConfig,
        *,
        validate_jobs: _ValidateJobs | None = None,
    ) -> None:
        self._app = app
        self.composition = composition
        self._validate_jobs = (
            validate_jobs
            if validate_jobs is not None
            else background_run(composition).validate
        )
        self.issues: list[CheckIssue] = []
        self.checks: list[CheckResult] = []
        self._missing_dependencies: list[ModuleNotFoundError] = []
        self.routers: tuple[APIRouter, ...] | None = None
        self._contract_routers: tuple[APIRouter, ...] | None = None
        self.registry: ErrorRegistry | None = None
        self.container: AsyncContainer | None = None
        self.description: CompositionInfo | None = None
        self.installers: list[Installer] = []
        self.schema: ValidatedSchema | None = None
        self._gate_types = GateTypes()
        self._uninstrumented_ports: Mapping[str, tuple[str, ...]] | None = None
        self._log = CheckLog(self.issues, self.checks)

    def __call__(self) -> Preparation:
        steps = (
            *self._preparation_steps(
                _CheckStep(
                    "routing.routers",
                    self._prepare_routers,
                    code="canon.routing.E001",
                    hint=(
                        "Contribute each router once and return a fresh empty "
                        "application router."
                    ),
                ),
                _CheckStep(
                    "handlers",
                    self._handlers,
                    code="canon.handlers.E001",
                    hint=(
                        "Keep one handler per exception across the application and "
                        "its features."
                    ),
                ),
            ),
            _CheckStep(
                "integrations.routes",
                self._integration_routes,
                ("routing.routers", "providers"),
            ),
            *self._integration_steps(
                self._prepare_integration, ("routing.routers", "providers")
            ),
            _CheckStep(
                "description.http",
                self._describe,
                ("routing.routers", "errors", "handlers"),
                code="canon.description.E001",
                hint="Ensure declared HTTP errors are present in the composed catalog.",
            ),
            _CheckStep(
                "routing.operation_ids", self._operation_ids, ("description.http",)
            ),
            _CheckStep("routing.paths", self._http_paths, ("description.http",)),
            self._log_references_step(
                lambda: (self.app.router, self._validation_app.router),
                ("routing.routers",),
            ),
            _CheckStep(
                ENDPOINT_DEPENDENCIES,
                self._http_dependencies,
                ("description.http", "providers"),
            ),
            _CheckStep(
                "providers.websocket",
                self._native_sockets,
                ("description.http", "providers"),
                code="canon.providers.E002",
                hint="Check endpoint injection annotations and wrapper metadata.",
                enabled=lambda: declares_native_sockets(
                    (self.app.router, *(self.routers or ()))
                ),
            ),
            self._lifespan_step(),
            _CheckStep(
                "providers.middleware",
                self._middleware_dependencies,
                ("providers",),
                code="canon.providers.E007",
                hint=(
                    "Pass each constructor argument once and bind injected services "
                    "at APP scope."
                ),
            ),
            _CheckStep(
                "contracts.http",
                self._contracts,
                ("description.http", "routing.operation_ids", "routing.paths"),
                code="canon.contracts.E001",
                hint="Match route response contracts to the composed error catalog.",
            ),
        )
        passed = self._run_steps(steps)
        if self.routers is not None and "providers" not in passed:
            self.checks.extend(
                skipped_provider_checks(
                    self.app,
                    self.composition,
                    self.routers,
                    reason=unmet_prerequisites(["providers"]),
                )
            )
        return self._preparation()

    @property
    def app(self) -> FastAPI:
        if self._app is None:
            raise CanonStateError("HTTP checks require an application")
        return self._app

    def provider_graph(self) -> Preparation:
        self._run_steps(self._preparation_steps())
        return self._preparation()

    def process(self) -> Preparation:
        self._run_steps(
            (
                *self._preparation_steps(),
                *self._integration_steps(self._reject_installer, ("providers",)),
                self._log_references_step(tuple),
                self._lifespan_step(),
            )
        )
        return self._preparation()

    def _integration_steps(
        self, action: Callable[[Integration], None], prerequisites: tuple[str, ...]
    ) -> Iterator[_CheckStep]:
        for integration in self.composition.integrations:
            yield _CheckStep(
                f"integrations.{type(integration).__name__}",
                partial(action, integration),
                prerequisites,
                code="canon.integrations.E002",
                hint=(
                    "Check the integration options and the routes and services it "
                    "depends on."
                ),
                enabled=lambda: not self._missing_dependencies,
            )

    def _log_references_step(
        self,
        routers: Callable[[], tuple[APIRouter, ...]],
        prerequisites: tuple[str, ...] = (),
    ) -> _CheckStep:
        return _CheckStep(
            "logging.references",
            lambda: self._logging_references(routers()),
            prerequisites,
            code="canon.logging.E001",
            hint="Use an endpoint, socket or job installed exactly once.",
            enabled=self._has_log_references,
        )

    def _lifespan_step(self) -> _CheckStep:
        check = (
            self._process_lifespans
            if self.composition.is_worker
            else self._lifespan_dependencies
        )
        return _CheckStep("providers.lifespan", check, ("providers",))

    def _preparation_steps(self, *http_steps: _CheckStep) -> tuple[_CheckStep, ...]:
        return (
            _CheckStep(
                "composition.installation",
                self._runtime_options,
                code="canon.composition.E001",
                hint=(
                    "Install before startup and OpenAPI generation; check integration "
                    "options."
                ),
            ),
            *http_steps,
            _CheckStep(
                "errors",
                self._prepare_errors,
                code="canon.errors.E001",
                hint=(
                    "Use compatible error definitions and one explicit application "
                    "type base."
                ),
            ),
            _CheckStep(
                "providers",
                self._providers,
                code="canon.providers.E001",
                hint=(
                    "Check the named provider sources and supply the missing Dishka "
                    "bindings."
                ),
            ),
        )

    def _run_steps(self, steps: tuple[_CheckStep, ...]) -> set[str]:
        passed: set[str] = set()
        for step in steps:
            if not step.enabled():
                continue
            unmet = [name for name in step.prerequisites if name not in passed]
            if unmet:
                reason = unmet_prerequisites(unmet)
                self.checks.append(CheckResult(step.name, "skipped", reason))
                continue
            before = len(self.checks)
            try:
                step.action()
            except (ConfigurationError, ModuleNotFoundError) as error:
                self._record_failure(step, error)
            else:
                results = self.checks[before:]
                if not results:
                    self.checks.append(CheckResult(step.name, "passed"))
                if all(result.status == "passed" for result in results):
                    passed.add(step.name)
        return passed

    def _preparation(self) -> Preparation:
        return Preparation(
            CheckReport(tuple(self.issues), tuple(self.checks)),
            self.routers or (),
            self.registry,
            self.container,
            self.description,
            self._missing_dependencies[0] if self._missing_dependencies else None,
            tuple(self.installers),
            self.schema,
            flatten_handlers(self.composition),
            self._gate_types,
        )

    def _record_failure(
        self, step: _CheckStep, error: ConfigurationError | ModuleNotFoundError
    ) -> None:
        if isinstance(error, ModuleNotFoundError):
            self._missing_dependencies.append(error)
        participants = {
            "providers": tuple(
                f.name
                for f in self.composition.features
                if f.providers or f.all_integrations
            ),
            "handlers": tuple(
                f.name for f in self.composition.features if f.exception_handlers
            ),
            "routing.routers": tuple(
                f.name for f in self.composition.features if f.routers
            ),
            "errors": tuple(
                f.name
                for f in self.composition.features
                if (registry := f.error_registry) is not None and registry.errors
            ),
        }
        issue = (
            error.issue
            if isinstance(error, WebSocketPathError)
            else CheckIssue(
                error.code if isinstance(error, IntegrationError) else step.code,
                str(error),
                error.hint if isinstance(error, IntegrationError) else step.hint,
                feature_names=participants.get(
                    step.name, tuple(f.name for f in self.composition.features)
                ),
                locations=self._provider_locations()
                if step.name == "providers"
                else (),
            )
        )
        self.issues.append(issue)
        self.checks.append(CheckResult(step.name, "failed"))

    def _provider_locations(self) -> tuple[str, ...]:
        locations: list[str] = []
        for feature in self.composition.features:
            locations.extend(qualified_name(p) for p in feature.providers)
        return tuple(locations)

    def _runtime_options(self) -> None:
        validate_runtime_options(self._app, self.composition)

    def _prepare_routers(self) -> None:
        self._contract_routers = prepare_feature_routers(self.app, self.composition)
        self.routers = () if self.composition.is_worker else self._contract_routers

    def _handlers(self) -> None:
        validate_handlers(self.app, self.composition)

    def _prepare_errors(self) -> None:
        source = self.composition.contract_source
        self.registry = prepare_registry(self._app, source, self._contract_routers)
        self.issues.extend(broad_error_issues(self.registry, source))

    def _providers(self) -> None:
        source = self.composition.contract_source
        routers = (
            self._contract_routers
            if self._contract_routers is not None
            else composition_routers(source)
        )
        if self._app is not None:
            routers = (self.app.router, *routers)
        self._gate_types = gate_types(
            source, routers, root_router(source, self._contract_routers)
        )
        if self.composition.is_worker and self._app is not None:
            worker = gate_types(self.composition, (self.app.router,), None)
            self._gate_types = replace(self._gate_types, references=worker.references)
        reject_unmatched_gates(self.composition, routers)
        prepared = prepare_container(
            self.composition,
            self.registry,
            self._gate_types,
            routers=routers,
        )
        container = prepared.container
        self._uninstrumented_ports = prepared.uninstrumented_ports
        self._validate_jobs(container)
        if self._app is not None:
            validate_credentials(container, self._gate_types.references)
        if (
            container is not None
            and self._app is not None
            and self._app.middleware_stack is not None
        ):
            raise FeatureConfigurationError(
                "features with providers must be installed before the app starts"
            )
        self.container = container

    def _integration_routes(self) -> None:
        check_integration_routes(
            self.app,
            self.composition,
            self._require_routers(),
            container=self.container,
            external=self._uses_external_container(),
            available=self._availability,
            log=self._log,
        )

    def _prepare_integration(self, integration: Integration) -> None:
        if self.composition.is_worker:
            self._reject_installer(integration)
        installer = integration.prepare(
            IntegrationContext(
                app=self.app,
                parts=integration_parts(self.composition, integration),
                routers=self._require_routers(),
                container=self.container,
                root_router=root_router(self.composition, self.routers),
                service=self.composition.service,
                available=partial(self._availability, frozenset()),
                log=self._log,
                feature_routers=tuple(
                    (feature.name, router)
                    for feature, router in owned_routers(self.composition)
                ),
            )
        )
        if installer is not None:
            self.installers.append(installer)

    def _reject_installer(self, integration: Integration) -> None:
        if integration.supports_worker:
            return
        if type(integration).prepare is not Integration.prepare:
            name = type(integration).__name__
            raise IntegrationError(
                "canon.integrations.E002",
                f"{name} installs into a FastAPI application, which a Worker does "
                "not provide",
                "Use a provider or a feature lifespan instead.",
            )

    @cached_property
    def _validation_app(self) -> FastAPI:
        application = self.app.router
        if self._can_reuse_schema:
            validation = copy(self.app)
            validation.state = State()
            validation.exception_handlers = self.app.exception_handlers.copy()
            validation.router = copy(application)
            validation.router.routes = []
            validation.router.on_startup = []
            validation.router.on_shutdown = []
        else:
            validation = FastAPI(
                openapi_url=None,
                dependencies=list(application.dependencies),
                generate_unique_id_function=application.generate_unique_id_function,
                default_response_class=application.default_response_class,
                responses=application.responses,
                include_in_schema=application.include_in_schema,
                max_body_size=self.app.max_body_size,
            )
            validation.router.prefix = application.prefix
        for router in self._require_routers():
            validation.include_router(router)
        return validation

    @cached_property
    def _can_reuse_schema(self) -> bool:
        if self.container is not None or self.installers:
            return False
        if type(self.app) is not FastAPI or type(self.app.router) is not APIRouter:
            return False
        replaced = vars(self.app).keys() & {"openapi", "include_router"}
        return not replaced and "include_router" not in vars(self.app.router)

    def _describe(self) -> None:
        self.description = describe_features(
            self.app,
            self.composition,
            validation_router=self._validation_app.router,
            registry=self.registry,
            mcp_endpoints=tuple(
                chain.from_iterable(
                    installer.mcp_endpoints for installer in self.installers
                )
            ),
            websocket_operations=tuple(
                chain.from_iterable(
                    installer.websocket_operations for installer in self.installers
                )
            ),
            mcp_operations=tuple(
                chain.from_iterable(
                    installer.mcp_operations for installer in self.installers
                )
            ),
            uninstrumented_ports=self._uninstrumented_ports,
        )

    def _operation_ids(self) -> None:
        check_operation_ids(
            self.app,
            self._require_description(),
            issues=self.issues,
            checks=self.checks,
        )

    def _has_log_references(self) -> bool:
        config = configured_logging(self.composition.integrations)
        if config is None:
            return False
        if config.jobs.exclude_success:
            return True
        return not self.composition.is_worker and any(
            not isinstance(item, str) for item in config.requests.exclude_success
        )

    def _logging_references(self, routers: tuple[APIRouter, ...]) -> None:
        from .log_references import check_references  # noqa: PLC0415 -- load transports only for references

        check_references(self.composition, *routers)

    def _http_paths(self) -> None:
        check_http_paths(
            self.app.router,
            self._validation_app.router,
            self.composition.features,
            known=(),
            issues=self.issues,
            checks=self.checks,
        )

    def _http_dependencies(self) -> None:
        check_http_dependencies(
            self.app,
            self._require_routers(),
            self._require_description(),
            external=self._uses_external_container(),
            available=self._availability,
            log=self._log,
        )

    def _native_sockets(self) -> None:
        check_native_sockets(
            (self.app.router, self._validation_app.router),
            self._require_description(),
            external=self._uses_external_container(),
            available=self._availability,
            log=self._log,
        )

    @property
    def _availability(self) -> Availability:
        return Availability(self.container, self._gate_types.supplied)

    def _lifespan_dependencies(self) -> None:
        lifespans = tuple(
            (feature.name, feature.lifespan)
            for feature in self.composition.features
            if feature.lifespan is not None
        )
        check_lifespan_dependencies(
            lifespans,
            self.container,
            external=self._uses_external_container(),
            log=self._log,
        )

    def _process_lifespans(self) -> None:
        check_process_lifespans(
            self.composition.features, self.container, log=self._log
        )

    def _middleware_dependencies(self) -> None:
        check_middleware_dependencies(
            (*self.composition.outer_middleware, *self.composition.middleware),
            self.container,
            external=self._uses_external_container(),
            log=self._log,
        )

    def _uses_external_container(self) -> bool:
        return uses_external_container(self.app, self.container)

    def _contracts(self) -> None:
        options = self.composition.errors
        findings = validate_error_installation(
            self.app,
            self._validation_app,
            flatten_handlers(self.composition),
            registry=self._require_registry(),
            include_validation_errors=options.include_validation_errors,
            include_http_exceptions=options.include_http_exceptions,
            include_unhandled_errors=options.include_unhandled_errors,
        )
        self.issues.extend(findings)
        document = self._validation_app.openapi_schema
        if document is None:
            return
        try:
            validate_gate_security(self._validation_app, document)
        except FeatureConfigurationError as error:
            raise IntegrationError(
                "canon.contracts.E001",
                str(error),
                "Set scheme_name on conflicting credentials or FastAPI dependencies.",
            ) from error
        if self._can_reuse_schema:
            self.schema = validated_schema(document, self._validation_app.router)

    def _require_routers(self) -> tuple[APIRouter, ...]:
        if self.routers is None:
            raise CanonStateError("Application checks require prepared routers")
        return self.routers

    def _require_registry(self) -> ErrorRegistry:
        if self.registry is None:
            raise CanonStateError("Application checks require an error catalog")
        return self.registry

    def _require_description(self) -> CompositionInfo:
        if self.description is None:
            raise CanonStateError("Application checks require a description")
        return self.description
