class CanonError(Exception):
    pass


class ConfigurationError(CanonError, ValueError):
    pass


class ErrorConfigurationError(ConfigurationError):
    pass


class FeatureConfigurationError(ErrorConfigurationError):
    pass


class ResponseConfigurationError(ErrorConfigurationError):
    pass


class MissingDependencyError(CanonError, ModuleNotFoundError):
    pass


class CanonStateError(CanonError, RuntimeError):
    pass


class ContainerUnavailableError(CanonStateError):
    pass
