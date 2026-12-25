class CanonError(Exception):
    pass


class ConfigurationError(CanonError, ValueError):
    pass


class ErrorConfigurationError(ConfigurationError):
    pass


class FeatureConfigurationError(ConfigurationError):
    pass


class ResponseConfigurationError(ConfigurationError):
    pass


class MissingDependencyError(CanonError, ModuleNotFoundError):
    pass


class CanonStateError(CanonError, RuntimeError):
    pass


class ContainerUnavailableError(CanonStateError):
    pass
