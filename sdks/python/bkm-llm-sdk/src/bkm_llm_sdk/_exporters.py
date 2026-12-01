"""OTLP endpoint/protocol resolution and signal exporter builders."""

from __future__ import annotations

import importlib
import os
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from opentelemetry.sdk._logs.export import LogRecordExporter
from opentelemetry.sdk.metrics.export import MetricExporter
from opentelemetry.sdk.trace.export import SpanExporter

from ._env import (
    _clean_str,
    _parse_positive_number,
    _resolve_headers,
    _scrub_invalid_otel_env,
)

_KNOWN_HTTP_SIGNAL_SUFFIXES = ("/v1/traces", "/v1/metrics", "/v1/logs")
_EXPORTER_SPECS: dict[tuple[str, str], tuple[str, str]] = {
    ("grpc", "TRACES"): (
        "opentelemetry.exporter.otlp.proto.grpc.trace_exporter",
        "OTLPSpanExporter",
    ),
    ("grpc", "METRICS"): (
        "opentelemetry.exporter.otlp.proto.grpc.metric_exporter",
        "OTLPMetricExporter",
    ),
    ("grpc", "LOGS"): (
        "opentelemetry.exporter.otlp.proto.grpc._log_exporter",
        "OTLPLogExporter",
    ),
    ("http", "TRACES"): (
        "opentelemetry.exporter.otlp.proto.http.trace_exporter",
        "OTLPSpanExporter",
    ),
    ("http", "METRICS"): (
        "opentelemetry.exporter.otlp.proto.http.metric_exporter",
        "OTLPMetricExporter",
    ),
    ("http", "LOGS"): (
        "opentelemetry.exporter.otlp.proto.http._log_exporter",
        "OTLPLogExporter",
    ),
}


def _infer_protocol_from_endpoint(endpoint: str | None) -> str:
    cleaned = _clean_str(endpoint)
    if not cleaned:
        return "http/protobuf"
    candidate = cleaned if "://" in cleaned else f"http://{cleaned}"
    try:
        parts = urlsplit(candidate)
        if parts.scheme.lower() in {"grpc", "grpcs"} or parts.port == 4317:
            return "grpc"
    except ValueError:
        pass
    return "http/protobuf"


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
    return urlunsplit(
        (parts.scheme, parts.netloc, new_path, parts.query, parts.fragment)
    )


def _append_http_traces_path(endpoint: str) -> str:
    return _append_http_signal_path(endpoint, "/v1/traces")


def _resolve_grpc_endpoint_and_insecure(
    endpoint: str, *, signal: str = "TRACES"
) -> tuple[str, bool | None]:
    has_scheme = "://" in endpoint
    parts = urlsplit(endpoint if has_scheme else f"http://{endpoint}")
    scheme = parts.scheme.lower()
    if has_scheme and scheme in {"grpc", "grpcs"}:
        normalized = parts.netloc + (
            parts.path if parts.path and parts.path != "/" else ""
        )
        default_insecure: bool | None = scheme == "grpc"
    elif has_scheme and scheme in {"http", "https"}:
        normalized = endpoint
        default_insecure = scheme == "http"
    else:
        normalized = endpoint
        default_insecure = True

    if (
        _clean_str(os.environ.get(f"OTEL_EXPORTER_OTLP_{signal}_INSECURE")) is not None
        or _clean_str(os.environ.get("OTEL_EXPORTER_OTLP_INSECURE")) is not None
    ):
        return normalized, None
    if (
        _clean_str(os.environ.get(f"OTEL_EXPORTER_OTLP_{signal}_CERTIFICATE"))
        is not None
        or _clean_str(os.environ.get("OTEL_EXPORTER_OTLP_CERTIFICATE")) is not None
    ):
        return normalized, False
    return normalized, default_insecure


def _resolve_signal_endpoint_and_protocol(
    *,
    raw_explicit_ep: str | None,
    raw_signal_ep: str | None,
    raw_general_ep: str | None,
    explicit_protocol: str | None,
    signal: str,
) -> tuple[str | None, bool, str]:
    resolved_ep = raw_explicit_ep or raw_signal_ep or raw_general_ep
    is_signal_ep = raw_explicit_ep is None and raw_signal_ep is not None
    resolved_proto = (
        _clean_str(explicit_protocol)
        or _clean_str(os.environ.get(f"OTEL_EXPORTER_OTLP_{signal}_PROTOCOL"))
        or _clean_str(os.environ.get("OTEL_EXPORTER_OTLP_PROTOCOL"))
        or _infer_protocol_from_endpoint(resolved_ep)
    )
    return resolved_ep, is_signal_ep, resolved_proto


def _load_exporter_class(transport: str, signal: str) -> Any:
    mod_name, cls_name = _EXPORTER_SPECS[(transport, signal)]
    return getattr(importlib.import_module(mod_name), cls_name)


def _build_otlp_signal_exporter(
    *,
    signal: str,
    signal_path: str,
    endpoint: str | None,
    api_key: str | None,
    protocol: str,
    headers: Mapping[str, str] | str | None = None,
    compression: str | None = None,
    explicit_api_key: bool = False,
    preserve_endpoint_path: bool = False,
    timeout: float | None = None,
) -> Any:
    proto = protocol.strip().lower()
    is_grpc = proto == "grpc"
    resolved_headers = _resolve_headers(
        api_key=api_key,
        headers=headers,
        explicit_api_key=explicit_api_key,
        lowercase_keys=is_grpc,
        signal=signal,
    )
    comp_name = (
        _clean_str(compression)
        or _clean_str(os.environ.get(f"OTEL_EXPORTER_OTLP_{signal}_COMPRESSION"))
        or _clean_str(os.environ.get("OTEL_EXPORTER_OTLP_COMPRESSION"))
        or "gzip"
    ).lower()
    resolved_timeout = (
        _parse_positive_number(timeout, name="timeout")
        or _parse_positive_number(
            os.environ.get(f"OTEL_EXPORTER_OTLP_{signal}_TIMEOUT"),
            name=f"OTEL_EXPORTER_OTLP_{signal}_TIMEOUT",
        )
        or _parse_positive_number(
            os.environ.get("OTEL_EXPORTER_OTLP_TIMEOUT"),
            name="OTEL_EXPORTER_OTLP_TIMEOUT",
        )
        or 10.0
    )

    with _scrub_invalid_otel_env(
        endpoint_omitted=not bool(endpoint), proto=proto, signal=signal
    ):
        exporter_cls = _load_exporter_class("grpc" if is_grpc else "http", signal)
        if is_grpc:
            import grpc

            comp_enum: Any = grpc.Compression
        else:
            from opentelemetry.exporter.otlp.proto.http import Compression

            comp_enum = Compression

        comp_map = {
            "gzip": comp_enum.Gzip,
            "deflate": comp_enum.Deflate,
            "none": comp_enum.NoCompression,
        }
        kwargs: dict[str, Any] = {
            "compression": comp_map.get(comp_name, comp_enum.Gzip),
            "timeout": float(resolved_timeout),
        }
        if endpoint:
            if is_grpc:
                grpc_ep, grpc_insecure = _resolve_grpc_endpoint_and_insecure(
                    endpoint, signal=signal
                )
                kwargs["endpoint"] = grpc_ep
                if grpc_insecure is not None:
                    kwargs["insecure"] = grpc_insecure
            else:
                http_ep = endpoint if "://" in endpoint else f"http://{endpoint}"
                kwargs["endpoint"] = (
                    http_ep
                    if preserve_endpoint_path
                    else _append_http_signal_path(http_ep, signal_path)
                )
        if resolved_headers:
            kwargs["headers"] = resolved_headers
        return exporter_cls(**kwargs)


def _build_otlp_exporter(
    endpoint: str | None,
    api_key: str | None,
    protocol: str,
    headers: Mapping[str, str] | str | None = None,
    compression: str | None = None,
    *,
    explicit_api_key: bool = False,
    is_traces_endpoint: bool = False,
    timeout: float | None = None,
) -> SpanExporter:
    return _build_otlp_signal_exporter(
        signal="TRACES",
        signal_path="/v1/traces",
        endpoint=endpoint,
        api_key=api_key,
        protocol=protocol,
        headers=headers,
        compression=compression,
        explicit_api_key=explicit_api_key,
        preserve_endpoint_path=is_traces_endpoint,
        timeout=timeout,
    )


def _build_otlp_metric_exporter(
    endpoint: str | None,
    api_key: str | None,
    protocol: str,
    headers: Mapping[str, str] | str | None = None,
    compression: str | None = None,
    *,
    explicit_api_key: bool = False,
    is_metrics_endpoint: bool = False,
    timeout: float | None = None,
) -> MetricExporter:
    return _build_otlp_signal_exporter(
        signal="METRICS",
        signal_path="/v1/metrics",
        endpoint=endpoint,
        api_key=api_key,
        protocol=protocol,
        headers=headers,
        compression=compression,
        explicit_api_key=explicit_api_key,
        preserve_endpoint_path=is_metrics_endpoint,
        timeout=timeout,
    )


def _build_otlp_log_exporter(
    endpoint: str | None,
    api_key: str | None,
    protocol: str,
    headers: Mapping[str, str] | str | None = None,
    compression: str | None = None,
    *,
    explicit_api_key: bool = False,
    is_logs_endpoint: bool = False,
    timeout: float | None = None,
) -> LogRecordExporter:
    return _build_otlp_signal_exporter(
        signal="LOGS",
        signal_path="/v1/logs",
        endpoint=endpoint,
        api_key=api_key,
        protocol=protocol,
        headers=headers,
        compression=compression,
        explicit_api_key=explicit_api_key,
        preserve_endpoint_path=is_logs_endpoint,
        timeout=timeout,
    )
