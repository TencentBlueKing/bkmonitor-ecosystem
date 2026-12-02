"""OTLP HTTP/Protobuf signal exporter builders delegating standard env vars to OTel SDK."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk._logs.export import LogRecordExporter
from opentelemetry.sdk.metrics.export import MetricExporter
from opentelemetry.sdk.trace.export import SpanExporter

from ._env import _clean_str, _resolve_headers

_KNOWN_HTTP_SIGNAL_SUFFIXES = ("/v1/traces", "/v1/metrics", "/v1/logs")


def _append_http_signal_path(endpoint: str, signal_path: str) -> str:
    candidate = endpoint if "://" in endpoint else f"http://{endpoint}"
    parts = urlsplit(candidate)
    path = parts.path.rstrip("/")
    for suffix in _KNOWN_HTTP_SIGNAL_SUFFIXES:
        if path.endswith(suffix):
            path = path[: -len(suffix)].rstrip("/")
            break
    normalized_suffix = signal_path if signal_path.startswith("/") else f"/{signal_path}"
    new_path = f"{path}{normalized_suffix}" if path else normalized_suffix
    return urlunsplit((parts.scheme, parts.netloc, new_path, parts.query, parts.fragment))


def _append_http_traces_path(endpoint: str) -> str:
    return _append_http_signal_path(endpoint, "/v1/traces")


def _build_otlp_signal_exporter(
    *,
    exporter_cls: type[Any],
    signal: str,
    signal_path: str,
    endpoint: str | None,
    api_key: str | None,
    headers: Mapping[str, str] | str | None = None,
) -> Any:
    kwargs: dict[str, Any] = {}
    cleaned_ep = _clean_str(endpoint)
    if cleaned_ep:
        http_ep = cleaned_ep if "://" in cleaned_ep else f"http://{cleaned_ep}"
        kwargs["endpoint"] = _append_http_signal_path(http_ep, signal_path)

    resolved_headers = _resolve_headers(api_key=api_key, headers=headers, signal=signal)
    if resolved_headers:
        kwargs["headers"] = resolved_headers
    return exporter_cls(**kwargs)


def _build_otlp_exporter(
    endpoint: str | None,
    api_key: str | None,
    headers: Mapping[str, str] | str | None = None,
) -> SpanExporter:
    return _build_otlp_signal_exporter(
        exporter_cls=OTLPSpanExporter,
        signal="TRACES",
        signal_path="/v1/traces",
        endpoint=endpoint,
        api_key=api_key,
        headers=headers,
    )


def _build_otlp_metric_exporter(
    endpoint: str | None,
    api_key: str | None,
    headers: Mapping[str, str] | str | None = None,
) -> MetricExporter:
    return _build_otlp_signal_exporter(
        exporter_cls=OTLPMetricExporter,
        signal="METRICS",
        signal_path="/v1/metrics",
        endpoint=endpoint,
        api_key=api_key,
        headers=headers,
    )


def _build_otlp_log_exporter(
    endpoint: str | None,
    api_key: str | None,
    headers: Mapping[str, str] | str | None = None,
) -> LogRecordExporter:
    return _build_otlp_signal_exporter(
        exporter_cls=OTLPLogExporter,
        signal="LOGS",
        signal_path="/v1/logs",
        endpoint=endpoint,
        api_key=api_key,
        headers=headers,
    )
