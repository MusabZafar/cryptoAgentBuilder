"""Domain-level exceptions mapped cleanly by presentation adapters."""


class DomainError(Exception):
    """Base exception for domain and application failures."""


class InvalidCoinQueryError(DomainError):
    """Raised when a user-supplied coin identifier or search query is invalid."""


class CoinNotFoundError(DomainError):
    """Raised when no cryptocurrency matches the supplied identifier."""


class RateLimitError(DomainError):
    """Raised when an upstream market data provider rejects requests with 429."""


class UpstreamServiceError(DomainError):
    """Raised when an external provider returns an unexpected HTTP or network error."""


class ConfigurationError(DomainError):
    """Raised when required runtime API keys or settings are missing."""


class AnalysisAlreadyRunningError(DomainError):
    """Raised when starting a crew analysis while another job is active."""

    def __init__(self, message: str, active_job_id: str) -> None:
        super().__init__(message)
        self.active_job_id = active_job_id


class JobNotFoundError(DomainError):
    """Raised when looking up an unknown analysis job ID."""
