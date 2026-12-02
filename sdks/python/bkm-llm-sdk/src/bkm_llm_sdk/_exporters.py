"""OTLP HTTP/Protobuf signal exporter builders delegating standard env vars to OTel SDK."""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk._logs.export import LogRecordExporter
from opentelemetry.sdk.metrics.export import MetricExporter
from opentelemetry.sdk.trace.export import SpanExporter
from opentelemetry.util.re import parse_env_headers

_KNOWN_HTTP_SIGNAL_SUFFIXES = ("/v1/traces", "/v1/metrics", "/v1/logs")


def _clean_str(value: str | None) -> str | None:
    return value.strip() or None if value is not None else None


def _parse_header_pairs(raw: Mapping[str, str] | str | None) -> list[tuple[str, str]]:
    if isinstance(raw, str):
        return [(k.strip(), v) for k, v in parse_env_headers(raw, liberal=True).items() if k.strip()] if _clean_str(raw) else []
    if isinstance(raw, Mapping):
        return [(str(k).strip(), str(v)) for k, v in raw.items() if str(k).strip()]
    return []


def _resolve_headers(
    api_key: str | None,
    headers: Mapping[str, str] | str | None,
    *,
    signal: str = "TRACES",
) -> dict[str, str] | None:
    """Merge explicit api_key/headers with standard OTEL_EXPORTER_OTLP*_HEADERS; returns None if neither is set."""
    cleaned_key = _clean_str(api_key)
    explicit_pairs = _parse_header_pairs(headers)
    if not cleaned_key and not explicit_pairs:
        return None

    by_lower: dict[str, tuple[str, str]] = {}
    for layer in (
        _parse_header_pairs(os.environ.get("OTEL_EXPORTER_OTLP_HEADERS")),
        _parse_header_pairs(os.environ.get(f"OTEL_EXPORTER_OTLP_{signal}_HEADERS")),
        explicit_pairs,
    ):
        for k, v in layer:
            by_lower[k.lower()] = (k, v)

    if cleaned_key and not any(k.lower() == "x-bk-token" for k, _ in explicit_pairs):
        by_lower["x-bk-token"] = ("x-bk-token", cleaned_key)

    return dict(by_lower.values()) or None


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
