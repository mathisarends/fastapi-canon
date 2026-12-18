class ConfigurationError(ValueError):
    pass


class ErrorConfigurationError(ConfigurationError):
    pass


class FeatureConfigurationError(ErrorConfigurationError):
    pass


class ResponseConfigurationError(ErrorConfigurationError):
    pass
