"""Prometheus metrics: HTTP metrics from the instrumentator plus shared resilience metrics."""

from fastapi import FastAPI
from prometheus_client import Gauge, Histogram
from prometheus_fastapi_instrumentator import Instrumentator

# 0 = closed, 1 = half-open, 2 = open
CIRCUIT_BREAKER_STATE = Gauge(
    "taborapp_circuit_breaker_state",
    "Circuit breaker state per downstream target (0=closed, 1=half-open, 2=open)",
    ["target"],
)

DOWNSTREAM_REQUEST_DURATION = Histogram(
    "taborapp_downstream_request_duration_seconds",
    "Duration of calls to downstream services (per attempt)",
    ["target"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0),
)


def setup_metrics(app: FastAPI) -> None:
    Instrumentator(
        excluded_handlers=["/metrics", "/health/.*"],
        should_group_status_codes=False,
    ).instrument(app).expose(app, endpoint="/metrics", include_in_schema=False)
