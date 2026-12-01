"""Pytest fixtures to reset OpenTelemetry global providers between tests."""

from __future__ import annotations

import pytest
from opentelemetry import _logs, metrics, trace

import bkm_llm_sdk
from bkm_llm_sdk import sdk as sdk_mod


@pytest.fixture(autouse=True)
def reset_otel_tracer_provider() -> None:
    yield
    bkm_llm_sdk.shutdown()
    sdk_mod._SHUTDOWN_PROVIDERS.clear()
    sdk_mod._SHUTDOWN_METER_PROVIDERS.clear()
    sdk_mod._SHUTDOWN_LOGGER_PROVIDERS.clear()
    trace._TRACER_PROVIDER = None
    trace._TRACER_PROVIDER_SET_ONCE._done = False
    metrics._internal._METER_PROVIDER = None
    metrics._internal._METER_PROVIDER_SET_ONCE._done = False
    _logs._internal._LOGGER_PROVIDER = None
    _logs._internal._LOGGER_PROVIDER_SET_ONCE._done = False
