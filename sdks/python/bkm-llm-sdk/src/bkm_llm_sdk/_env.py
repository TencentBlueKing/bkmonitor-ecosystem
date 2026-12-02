"""Minimal LoongSuite default env setup, Resource builder, and header merging."""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping

from opentelemetry.sdk.resources import Resource
from opentelemetry.util.re import parse_env_headers

_DEFAULT_MAX_ATTRIBUTE_LENGTH = 65536


def _default_baggage_predicate(key: str) -> bool:
    return isinstance(key, str) and (
        key.startswith("gen_ai.") or key in {"user.id", "session.id"}
    )


def _clean_str(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _configure_default_env(
    capture_content: bool | None,
    *,
    enable_logs: bool = False,
) -> None:
    """Set LoongSuite GenAI defaults without overriding user-provided standard OTEL_* env vars."""
    raw_opt_in = os.environ.get("OTEL_SEMCONV_STABILITY_OPT_IN", "")
    tokens = [tok.strip() for tok in raw_opt_in.split(",") if tok.strip()]
    if "gen_ai_latest_experimental" not in tokens:
        tokens.append("gen_ai_latest_experimental")
    os.environ["OTEL_SEMCONV_STABILITY_OPT_IN"] = ",".join(tokens)
    try:
        from opentelemetry.util.genai._configuration import is_experimental_mode

        is_experimental_mode.cache_clear()
    except Exception:
        pass

    if capture_content is not None:
        os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = (
            "SPAN_ONLY" if capture_content else "NO_CONTENT"
        )
    elif not _clean_str(
        os.environ.get("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT")
    ):
        os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = "SPAN_ONLY"

    os.environ.setdefault("OTEL_INSTRUMENTATION_GENAI_EMIT_EVENT", "false")
    current_logs_exporter = _clean_str(os.environ.get("OTEL_LOGS_EXPORTER"))
    if enable_logs:
        if not current_logs_exporter or current_logs_exporter.lower() == "none":
            os.environ["OTEL_LOGS_EXPORTER"] = "otlp"
    elif not current_logs_exporter:
        os.environ["OTEL_LOGS_EXPORTER"] = "none"
    os.environ.setdefault("OTEL_EXPORTER_OTLP_COMPRESSION", "gzip")


def _resolve_headers(
    api_key: str | None,
    headers: Mapping[str, str] | str | None,
    *,
    signal: str = "TRACES",
) -> dict[str, str] | None:
    """Merge explicit api_key/headers with standard OTEL_EXPORTER_OTLP*_HEADERS; returns None if neither is set."""
    cleaned_key = _clean_str(api_key)
    has_explicit_headers = (
        bool(_clean_str(headers)) if isinstance(headers, str) else bool(headers)
    )
    if not cleaned_key and not has_explicit_headers:
        return None

    merged: dict[str, str] = {}
    key_map: dict[str, str] = {}

    def _merge_layer(raw: Mapping[str, str] | str | None) -> set[str]:
        layer_keys: set[str] = set()
        if raw is None:
            return layer_keys
        items: Iterable[tuple[str, str]]
        if isinstance(raw, str):
            if not _clean_str(raw):
                return layer_keys
            items = parse_env_headers(raw, liberal=True).items()
        elif isinstance(raw, Mapping):
            items = ((str(k), str(v)) for k, v in raw.items())
        else:
            return layer_keys

        for raw_k, raw_v in items:
            k_str = raw_k.strip()
            if not k_str:
                continue
            lk = k_str.lower()
            prev_k = key_map.get(lk)
            if prev_k is not None and prev_k != k_str:
                merged.pop(prev_k, None)
            key_map[lk] = k_str
            merged[k_str] = raw_v
            layer_keys.add(lk)
        return layer_keys

    _merge_layer(os.environ.get("OTEL_EXPORTER_OTLP_HEADERS"))
    _merge_layer(os.environ.get(f"OTEL_EXPORTER_OTLP_{signal}_HEADERS"))
    explicit_keys = _merge_layer(headers)

    if cleaned_key and "x-bk-token" not in explicit_keys:
        _merge_layer({"x-bk-token": cleaned_key})

    if not merged:
        return None
    return merged


def _build_resource(explicit_app_name: str | None) -> Resource:
    if explicit_app_name:
        return Resource.create({"service.name": explicit_app_name})
    resource = Resource.create()
    raw_svc = resource.attributes.get("service.name")
    existing_svc = _clean_str(str(raw_svc)) if raw_svc is not None else None
    if (
        not existing_svc
        or existing_svc == "unknown_service"
        or existing_svc.startswith("unknown_service:")
    ):
        return Resource.create({"service.name": "bkmonitor-llm-agent"})
    return resource
