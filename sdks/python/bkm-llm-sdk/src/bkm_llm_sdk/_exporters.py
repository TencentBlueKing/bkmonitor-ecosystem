# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""OTLP HTTP/Protobuf signal exporter builders delegating native OTel env vars to OTel SDK."""

from __future__ import annotations

import importlib
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from opentelemetry.exporter.otlp.proto.http import Compression
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.metrics.export import MetricExporter
from opentelemetry.sdk.trace.export import SpanExporter
from opentelemetry.util.re import parse_env_headers


def _load_otel_logs() -> tuple[Any, Any, Any, Any]:
    """Load OTel logs APIs, preferring stable >=1.46 modules and falling back to legacy _logs."""
    try:
        return (
            importlib.import_module("opentelemetry.logs"),
            importlib.import_module("opentelemetry.exporter.otlp.proto.http.log_exporter").OTLPLogExporter,
            importlib.import_module("opentelemetry.sdk.logs").LoggerProvider,
            importlib.import_module("opentelemetry.sdk.logs.export").BatchLogRecordProcessor,
        )
    except ImportError:
        return (
            importlib.import_module("opentelemetry._logs"),
            importlib.import_module("opentelemetry.exporter.otlp.proto.http._log_exporter").OTLPLogExporter,
            importlib.import_module("opentelemetry.sdk._logs").LoggerProvider,
            importlib.import_module("opentelemetry.sdk._logs.export").BatchLogRecordProcessor,
        )


otel_logs, OTLPLogExporter, LoggerProvider, BatchLogRecordProcessor = _load_otel_logs()

_KNOWN_HTTP_SIGNAL_SUFFIXES = ("/v1/traces", "/v1/metrics", "/v1/logs")


def _clean_str(value: str | None) -> str | None:
    return value.strip() or None if value is not None else None


def _parse_headers(raw: Mapping[str, str] | str | None) -> list[tuple[str, str]]:
    if isinstance(raw, str):
        return (
            [(k.strip(), v) for k, v in parse_env_headers(raw, liberal=True).items() if k.strip()]
            if _clean_str(raw)
            else []
        )
    if isinstance(raw, Mapping):
        return [(str(k).strip(), str(v)) for k, v in raw.items() if str(k).strip()]
    return []


def _resolve_headers(api_key: str | None, headers: Mapping[str, str] | str | None) -> dict[str, str] | None:
    """Resolve explicit caller headers and api_key without reading OTEL_EXPORTER_OTLP*_HEADERS."""
    cleaned_key = _clean_str(api_key)
    explicit = _parse_headers(headers)
    if not cleaned_key and not explicit:
        return None
    by_lower: dict[str, tuple[str, str]] = {}
    for k, v in explicit:
        by_lower[k.lower()] = (k, v)
    if cleaned_key and "x-bk-token" not in by_lower:
        by_lower["x-bk-token"] = ("x-bk-token", cleaned_key)
    return dict(by_lower.values()) or None


def _append_http_signal_path(endpoint: str, signal_path: str) -> str:
    parts = urlsplit(endpoint if "://" in endpoint else f"http://{endpoint}")
    path = parts.path.rstrip("/")
    for suffix in _KNOWN_HTTP_SIGNAL_SUFFIXES:
        if path.endswith(suffix):
            path = path[: -len(suffix)].rstrip("/")
            break
    new_path = f"{path}{signal_path}" if path else signal_path
    return urlunsplit((parts.scheme, parts.netloc, new_path, parts.query, parts.fragment))


@dataclass(frozen=True, repr=False)
class _ExporterConfig:
    endpoint: str | None
    api_key: str | None
    headers: Mapping[str, str] | str | None
    compression: str | None


def _build_otlp_signal_exporter(exporter_cls: type[Any], signal: str, config: _ExporterConfig) -> Any:
    kwargs: dict[str, Any] = {}
    if config.endpoint:
        kwargs["endpoint"] = _append_http_signal_path(config.endpoint, f"/v1/{signal}")
    headers = _resolve_headers(config.api_key, config.headers)
    if headers:
        kwargs["headers"] = headers

    if config.compression is not None:
        kwargs["compression"] = Compression(config.compression)
    elif not (
        os.getenv(f"OTEL_EXPORTER_OTLP_{signal.upper()}_COMPRESSION") or os.getenv("OTEL_EXPORTER_OTLP_COMPRESSION")
    ):
        kwargs["compression"] = Compression.Gzip
    return exporter_cls(**kwargs)


def _build_otlp_exporter(config: _ExporterConfig) -> SpanExporter:
    return _build_otlp_signal_exporter(OTLPSpanExporter, "traces", config)


def _build_otlp_metric_exporter(config: _ExporterConfig) -> MetricExporter:
    return _build_otlp_signal_exporter(OTLPMetricExporter, "metrics", config)


def _build_otlp_log_exporter(config: _ExporterConfig) -> Any:
    return _build_otlp_signal_exporter(OTLPLogExporter, "logs", config)
