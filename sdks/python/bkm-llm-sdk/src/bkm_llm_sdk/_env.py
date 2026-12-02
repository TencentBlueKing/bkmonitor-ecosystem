"""Minimal LoongSuite default env setup, Resource builder, and header merging."""

from __future__ import annotations

import os
from collections.abc import Mapping

from opentelemetry.sdk.resources import Resource
from opentelemetry.util.re import parse_env_headers

_DEFAULT_MAX_ATTRIBUTE_LENGTH = 65536


def _default_baggage_predicate(key: str) -> bool:
    return isinstance(key, str) and (key.startswith("gen_ai.") or key in {"user.id", "session.id"})


def _clean_str(value: str | None) -> str | None:
    return value.strip() or None if value is not None else None


def _configure_default_env(capture_content: bool | None, *, enable_logs: bool = False) -> None:
    """Set LoongSuite GenAI defaults without overriding user-provided standard OTEL_* env vars."""
    tokens = [tok.strip() for tok in os.environ.get("OTEL_SEMCONV_STABILITY_OPT_IN", "").split(",") if tok.strip()]
    if "gen_ai_latest_experimental" not in tokens:
        tokens.append("gen_ai_latest_experimental")
    os.environ["OTEL_SEMCONV_STABILITY_OPT_IN"] = ",".join(tokens)
    try:
        from opentelemetry.util.genai._configuration import is_experimental_mode

        is_experimental_mode.cache_clear()
    except Exception:
        pass

    if capture_content is not None:
        os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = "SPAN_ONLY" if capture_content else "NO_CONTENT"
    elif not _clean_str(os.environ.get("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT")):
        os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = "SPAN_ONLY"

    os.environ.setdefault("OTEL_INSTRUMENTATION_GENAI_EMIT_EVENT", "false")
    cur_logs = _clean_str(os.environ.get("OTEL_LOGS_EXPORTER"))
    if enable_logs and (not cur_logs or cur_logs.lower() == "none"):
        os.environ["OTEL_LOGS_EXPORTER"] = "otlp"
    elif not enable_logs and not cur_logs:
        os.environ["OTEL_LOGS_EXPORTER"] = "none"
    os.environ.setdefault("OTEL_EXPORTER_OTLP_COMPRESSION", "gzip")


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


def _build_resource(explicit_service_name: str | None) -> Resource:
    if explicit_service_name:
        return Resource.create({"service.name": explicit_service_name})
    resource = Resource.create()
    svc = _clean_str(str(resource.attributes.get("service.name") or ""))
    if not svc or svc == "unknown_service" or svc.startswith("unknown_service:"):
        return Resource.create({"service.name": "bkmonitor-llm-agent"})
    return resource
