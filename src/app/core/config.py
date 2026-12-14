"""Service configuration. Every value comes from the environment (or a local .env file)."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    service_name: str = "event-service"
    port: int = 8000
    log_level: str = "INFO"

    # Own database only (database-per-service).
    database_url: str

    # Token validation. OIDC_ISSUER_URL is the public realm URL found in the `iss` claim.
    # OIDC_INTERNAL_URL is the same realm reached from inside the cluster (defaults to the issuer).
    oidc_issuer_url: str
    oidc_internal_url: str | None = None
    oidc_audience: str = "taborapp-api"

    cors_origins: str = ""

    # Feature flags file, mounted from a ConfigMap and re-read periodically.
    features_file: str = "/config/features.yaml"
    features_reload_seconds: int = 30

    # Member Service (internal REST) and resilience of the call.
    member_service_url: str = "http://member-service:8000"
    http_timeout_ms: int = 500
    retry_attempts: int = 3
    cb_fail_max: int = 5
    cb_reset_seconds: int = 30

    # Service account used by the background re-verification job (no user token available there).
    service_client_id: str = "event-service"
    service_client_secret: str = ""
    reverify_interval_seconds: int = 60

    seed_data: bool = False

    @property
    def realm_url(self) -> str:
        return (self.oidc_internal_url or self.oidc_issuer_url).rstrip("/")

    @property
    def jwks_url(self) -> str:
        return f"{self.realm_url}/protocol/openid-connect/certs"

    @property
    def token_url(self) -> str:
        return f"{self.realm_url}/protocol/openid-connect/token"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
