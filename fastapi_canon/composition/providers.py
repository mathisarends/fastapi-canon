from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from dishka import (
    DEFAULT_COMPONENT,
    AsyncContainer,
    DependencyKey,
    Provider,
    Scope,
    make_async_container,
)
from dishka.exception_base import DishkaError
from fastapi import APIRouter

from fastapi_canon.diagnostics import qualified_name
from fastapi_canon.error import ErrorCatalog
from fastapi_canon.errors import FeatureConfigurationError
from fastapi_canon.integration import (
    Integration,
    IntegrationError,
    ProviderContext,
    integration_kind,
)
from fastapi_canon.routing import GateResult

from .configuration import CompositionConfig, gate_results, provider_overrides
from .integration_routes import GateTypes
from .scopes import gate_value_provider, scoped_factories, scoped_providers
from .sockets import drain_provider, serves_websockets, websockets_imported

if TYPE_CHECKING:
    from .feature import Feature


def prepare_container(
    composition: CompositionConfig,
    errors: ErrorCatalog | None,
    gates: GateTypes,
    *,
    routers: tuple[APIRouter, ...],
) -> PreparedContainer:
    reject_duplicate_contributions(
        composition.all_features, "providers", "provider source"
    )
    materialized = materialize_providers(
        flatten_provider_sources(composition.all_features)
    )
    reject_duplicate_materialized_providers(materialized)
    providers = tuple(item.provider for item in materialized)
    owners: dict[DependencyKey, str] = {}
    for item in materialized:
        owners.update(
            dict.fromkeys(
                provided_keys(item.provider), f"feature {item.feature_name!r}"
            )
        )
    for integration in composition.all_integrations:
        contributed = tuple(
            integration.providers(
                ProviderContext(
                    integration_parts(composition, integration),
                    providers,
                    errors,
                    service=composition.service,
                )
            )
        )
        reject_shadowed_bindings(integration, contributed, owners)
        providers = (*providers, *contributed)
    if serves_websockets(routers) or (providers and websockets_imported()):
        drain = drain_provider()
        reject_bound_drain(drain, owners)
        providers = (*providers, drain)
    reject_unmatched_gates(gates, gate_results(composition.overrides))
    override_sources = provider_overrides(composition.overrides)
    if override_sources:
        materialized_overrides = materialize_providers(
            tuple(("overrides", source) for source in override_sources)
        )
        reject_duplicate_materialized_providers(
            (*materialized, *materialized_overrides)
        )
        overrides = tuple(item.provider for item in materialized_overrides)
        reject_unmatched_overrides(providers, overrides)
        for provider in overrides:
            owners.update(
                dict.fromkeys(provided_keys(provider), "composition override")
            )
        providers = (*providers, *overrides)
    for integration in composition.all_integrations:
        contributed = tuple(
            integration.final_providers(
                ProviderContext(
                    integration_parts(composition, integration),
                    providers,
                    errors,
                    service=composition.service,
                )
            )
        )
        reject_shadowed_bindings(integration, contributed, owners)
        providers = (*providers, *contributed)
    providers = (*providers, *scoped_providers(providers, owners.keys()))
    if gates.supplied:
        session = session_gate_types(gates, providers, owners)
        providers = (*providers, gate_value_provider(gates.supplied, session=session))
    return PreparedContainer(
        make_container(providers), uninstrumented_ports(composition, materialized)
    )


def uninstrumented_ports(
    composition: CompositionConfig, materialized: tuple[MaterializedProvider, ...]
) -> Mapping[str, tuple[str, ...]] | None:
    telemetry = composition.telemetry
    if telemetry is None:
        return None
    listed = telemetry.uninstrumented_ports(
        integration_parts(composition, telemetry),
        tuple((item.feature_name, item.provider) for item in materialized),
    )
    if listed is None:
        return None
    ports: dict[str, tuple[str, ...]] = {}
    for feature, port in listed:
        ports[feature] = (*ports.get(feature, ()), qualified_name(port))
    return ports


def session_gate_types(
    gates: GateTypes,
    providers: tuple[Provider, ...],
    owners: dict[DependencyKey, str],
) -> frozenset[type]:
    session: set[type] = set()
    for value_type in gates.supplied:
        key = DependencyKey(value_type, DEFAULT_COMPONENT)
        if key not in owners:
            continue
        name = qualified_name(value_type)
        if not _declared_for_session(key, providers):
            raise FeatureConfigurationError(
                f"{owners[key]} also binds {name}, which a gate supplies. Remove the "
                f"provider. For SESSION services, declare from_context({value_type.__name__}, "
                "scope=Scope.SESSION) instead."
            )
        if value_type in gates.per_call:
            raise FeatureConfigurationError(
                f"{owners[key]} declares {name} at SESSION scope, but a WebSocket gate "
                "supplies it for each call. Require the gate on the WebSocket, or build "
                "on the value at REQUEST scope without from_context()."
            )
        session.add(value_type)
    return frozenset(session)


def integration_parts(
    composition: CompositionConfig, integration: Integration
) -> tuple[tuple[str, object], ...]:
    kind = integration_kind(type(integration))
    parts: list[tuple[str, object]] = []
    for feature in composition.all_features:
        parts.extend(
            (feature.name, part)
            for part in feature.all_integrations
            if integration_kind(part.integration) is kind
        )
    return tuple(parts)


def flatten_provider_sources(
    features: tuple[Feature, ...],
) -> tuple[tuple[str, Provider | Callable[[], Provider]], ...]:
    sources: list[tuple[str, Provider | Callable[[], Provider]]] = []
    for feature in features:
        sources.extend((feature.name, provider) for provider in feature.providers)
    return tuple(sources)


def reject_duplicate_contributions(
    features: tuple[Feature, ...], attribute: str, kind: str
) -> None:
    seen: dict[int, str] = {}
    for feature in features:
        values = getattr(feature, attribute)
        for value in values:
            previous = seen.get(id(value))
            if previous is not None:
                msg = (
                    f"features {previous!r} and {feature.name!r} contribute the "
                    f"same {kind} instance"
                )
                raise FeatureConfigurationError(msg)
            seen[id(value)] = feature.name


def materialize_providers(
    sources: tuple[tuple[str, Provider | Callable[[], Provider]], ...],
) -> tuple[MaterializedProvider, ...]:
    result: list[MaterializedProvider] = []
    for feature_name, source in sources:
        if isinstance(source, Provider):
            provider = source
        else:
            try:
                candidate: object = source()
            except Exception as error:
                msg = f"provider factory from feature {feature_name!r} failed"
                raise FeatureConfigurationError(msg) from error
            if not isinstance(candidate, Provider):
                msg = (
                    f"provider factory from feature {feature_name!r} returned "
                    f"{type(candidate).__name__}, expected Provider"
                )
                raise FeatureConfigurationError(msg)
            provider = candidate
        result.append(MaterializedProvider(feature_name, provider))
    return tuple(result)


def reject_duplicate_materialized_providers(
    providers: tuple[MaterializedProvider, ...],
) -> None:
    seen: dict[int, str] = {}
    for contribution in providers:
        previous = seen.get(id(contribution.provider))
        if previous is not None:
            msg = (
                f"provider sources from features {previous!r} and "
                f"{contribution.feature_name!r} produced the same Provider instance"
            )
            raise FeatureConfigurationError(msg)
        seen[id(contribution.provider)] = contribution.feature_name


def reject_shadowed_bindings(
    integration: Integration,
    contributed: tuple[Provider, ...],
    owners: dict[DependencyKey, str],
) -> None:
    claimant = f"integration {type(integration).__name__}"
    keys: list[DependencyKey] = []
    for provider in contributed:
        keys.extend(provided_keys(provider))
    for key in keys:
        if key in owners:
            raise IntegrationError(
                "canon.providers.E006",
                f"{owners[key]} binds {qualified_name(key.type_hint)}, which "
                f"{claimant} also binds",
                "Remove the duplicate binding or wrap the existing binding "
                "with a Dishka decorator in final_providers(). Declare integration bindings in "
                "providers() to make them replaceable with Composition.override(...).",
            )
    owners.update(dict.fromkeys(keys, claimant))


def reject_bound_drain(drain: Provider, owners: dict[DependencyKey, str]) -> None:
    for key in provided_keys(drain):
        if key in owners:
            raise FeatureConfigurationError(
                f"{owners[key]} also binds {qualified_name(key.type_hint)}. "
                "Remove the provider. The Composition supplies one drain."
            )
        owners[key] = "the Composition"


def reject_unmatched_overrides(
    providers: tuple[Provider, ...], overrides: tuple[Provider, ...]
) -> None:
    provided: set[DependencyKey] = set()
    for provider in providers:
        provided.update(provided_keys(provider))
    provided.update(scoped_factories(providers))
    for override in overrides:
        for key in provided_keys(override):
            if key not in provided:
                msg = (
                    f"override {type(override).__name__} provides "
                    f"{qualified_name(key.type_hint)}, which no feature provides"
                )
                raise FeatureConfigurationError(msg)


def reject_unmatched_gates(gates: GateTypes, results: tuple[GateResult, ...]) -> None:
    for result in results:
        if result.step.dependency not in gates.dependencies:
            raise FeatureConfigurationError(
                f"override replaces gate {result.name!r}, which no operation requires"
            )


def provided_keys(provider: Provider) -> tuple[DependencyKey, ...]:
    keys = (
        *(factory.provides for factory in provider.factories),
        *(alias.provides for alias in provider.aliases),
        *(variable.provides for variable in provider.context_vars),
    )
    return tuple(key.with_component(provider.component) for key in keys)


def make_container(providers: tuple[Provider, ...]) -> AsyncContainer | None:
    if not providers:
        return None
    try:
        return make_async_container(*providers)
    except DishkaError as error:
        msg = f"invalid Dishka provider graph: {error}"
        raise FeatureConfigurationError(msg) from error


def _declared_for_session(key: DependencyKey, providers: tuple[Provider, ...]) -> bool:
    bound = 0
    declared = 0
    for provider in providers:
        bound += provided_keys(provider).count(key)
        declared += sum(
            variable.scope is Scope.SESSION
            and variable.provides.with_component(provider.component) == key
            for variable in provider.context_vars
        )
    return bound == declared


@dataclass(frozen=True, slots=True)
class MaterializedProvider:
    feature_name: str
    provider: Provider


@dataclass(frozen=True, slots=True)
class PreparedContainer:
    container: AsyncContainer | None
    uninstrumented_ports: Mapping[str, tuple[str, ...]] | None
