"""Environment variable, header, resource, and batch-processor configuration helpers."""

from __future__ import annotations

import logging
import math
import os
import sys
import threading
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any

try:
    from opentelemetry.sdk._logs import LogRecordLimits as _LogRecordLimits
except ImportError:  # opentelemetry-sdk < 1.44.0
    _LogRecordLimits = None  # type: ignore[assignment,misc]
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanLimits
from opentelemetry.util.re import parse_env_headers

logger = logging.getLogger("bkm_llm_sdk.sdk")

_DEFAULT_MAX_ATTRIBUTE_LENGTH = 65536
_DEFAULT_METRIC_EXPORT_INTERVAL_MS = 60000
_MAX_TIMEOUT_SEC = threading.TIMEOUT_MAX


def _default_baggage_predicate(key: str) -> bool:
    return isinstance(key, str) and (
        key.startswith("gen_ai.") or key in {"user.id", "session.id"}
    )


def _is_truthy(value: str | None, *, default: bool = True) -> bool:
    if value is None:
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


def _clean_str(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _safe_log_val(raw: object) -> object:
    """Summarize oversized ints or strings so logging never hits CPython's 4300-digit int limit."""
    if isinstance(raw, int) and not isinstance(raw, bool) and raw.bit_length() > 1024:
        return f"<int bit_length={raw.bit_length()}>"
    if isinstance(raw, str) and len(raw) > 256:
        return f"{raw[:256]}...<len={len(raw)}>"
    return raw


def _parse_positive_int(raw: object, *, name: str) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw:
            return None
        try:
            val = int(raw)
        except (ValueError, OverflowError):
            logger.warning(
                "Invalid %s=%r; expected positive integer, ignoring.",
                name,
                _safe_log_val(raw),
            )
            return None
    elif isinstance(raw, int) and not isinstance(raw, bool):
        val = raw
    else:
        logger.warning(
            "Invalid %s=%r; expected positive integer, ignoring.",
            name,
            _safe_log_val(raw),
        )
        return None
    if val <= 0 or val > sys.maxsize:
        logger.warning(
            "Invalid %s=%r; must be in 1..%d, ignoring.",
            name,
            _safe_log_val(raw),
            sys.maxsize,
        )
        return None
    return val


def _parse_positive_number(
    raw: object,
    *,
    name: str,
    scale_to_sec: float = 1.0,
) -> int | float | None:
    if raw is None:
        return None
    val: int | float
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw:
            return None
        try:
            val = int(raw)
        except ValueError:
            try:
                val = float(raw)
            except ValueError:
                logger.warning(
                    "Invalid %s=%r; expected positive number, ignoring.",
                    name,
                    _safe_log_val(raw),
                )
                return None
    elif isinstance(raw, (int, float)) and not isinstance(raw, bool):
        val = raw
    else:
        logger.warning(
            "Invalid %s=%r; expected positive number, ignoring.",
            name,
            _safe_log_val(raw),
        )
        return None
    try:
        is_valid = (
            math.isfinite(val) and val > 0 and (val * scale_to_sec) <= _MAX_TIMEOUT_SEC
        )
    except OverflowError:
        is_valid = False
    if not is_valid:
        logger.warning(
            "Invalid %s=%r; must be a finite positive number within timeout bounds, ignoring.",
            name,
            _safe_log_val(raw),
        )
        return None
    return val


def _parse_attr_length_env(env_key: str, *, unset_value: int) -> int | None:
    raw = os.environ.get(env_key)
    if raw is None or not raw.strip():
        return None
    if raw.strip().lower() == "unset":
        return unset_value
    return _parse_positive_int(raw, name=env_key)


def _resolve_attr_length_limit(explicit_max_attr_len: int | None) -> int:
    if explicit_max_attr_len is not None:
        return explicit_max_attr_len
    for env_key in (
        "BKMONITOR_LLM_MAX_ATTRIBUTE_LENGTH",
        "OTEL_SPAN_ATTRIBUTE_VALUE_LENGTH_LIMIT",
        "OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT",
    ):
        parsed = _parse_attr_length_env(env_key, unset_value=SpanLimits.UNSET)
        if parsed is not None:
            return parsed
    return _DEFAULT_MAX_ATTRIBUTE_LENGTH


def _resolve_log_record_limits() -> Any:
    if _LogRecordLimits is None:
        return None
    global_len = _parse_attr_length_env(
        "OTEL_ATTRIBUTE_VALUE_LENGTH_LIMIT",
        unset_value=_LogRecordLimits.UNSET,
    )
    if global_len is None:
        global_len = _LogRecordLimits.UNSET
    log_len = _parse_attr_length_env(
        "OTEL_LOGRECORD_ATTRIBUTE_VALUE_LENGTH_LIMIT",
        unset_value=_LogRecordLimits.UNSET,
    )
    if log_len is None:
        log_len = global_len
    return _LogRecordLimits(
        max_attribute_length=global_len,
        max_log_record_attribute_length=log_len,
    )


def _configure_default_env(
    capture_content: bool,
    *,
    explicit_capture: bool = False,
    enable_logs: bool = False,
) -> None:
    """Set LoongSuite GenAI defaults without overriding user-provided environment variables."""
    raw_opt_in = os.environ.get("OTEL_SEMCONV_STABILITY_OPT_IN", "")
    tokens = [tok.strip() for tok in raw_opt_in.split(",") if tok.strip()]
    if not any(tok == "gen_ai_latest_experimental" for tok in tokens):
        tokens.append("gen_ai_latest_experimental")
    os.environ["OTEL_SEMCONV_STABILITY_OPT_IN"] = ",".join(tokens)
    try:
        from opentelemetry.util.genai._configuration import is_experimental_mode

        is_experimental_mode.cache_clear()
    except Exception:
        pass

    capture_val = "SPAN_ONLY" if capture_content else "NO_CONTENT"
    if explicit_capture or not _clean_str(
        os.environ.get("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT")
    ):
        os.environ["OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"] = capture_val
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
    explicit_api_key: bool = False,
    lowercase_keys: bool = False,
    signal: str = "TRACES",
) -> dict[str, str] | None:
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
    _merge_layer(os.environ.get("BKMONITOR_LLM_HEADERS"))
    explicit_keys = _merge_layer(headers)

    cleaned_key = _clean_str(api_key)
    if cleaned_key:
        if explicit_api_key and "x-bk-token" not in explicit_keys:
            _merge_layer({"x-bk-token": cleaned_key})
        elif "x-bk-token" not in key_map:
            _merge_layer({"x-bk-token": cleaned_key})

    if not merged:
        return None
    if lowercase_keys:
        return {k.lower(): v for k, v in merged.items()}
    return merged


@contextmanager
def _scrub_invalid_otel_env(
    *, endpoint_omitted: bool, proto: str, signal: str = "TRACES"
) -> Iterator[None]:
    """Temporarily hide blank endpoint / non-float gRPC timeout env vars from OTel exporter constructors."""
    saved: dict[str, str] = {}
    try:
        if endpoint_omitted:
            for key in (
                f"OTEL_EXPORTER_OTLP_{signal}_ENDPOINT",
                "OTEL_EXPORTER_OTLP_ENDPOINT",
            ):
                raw = os.environ.get(key)
                if raw is not None and not raw.strip():
                    saved[key] = os.environ.pop(key)
        if proto == "grpc":
            for t_key in (
                f"OTEL_EXPORTER_OTLP_{signal}_TIMEOUT",
                "OTEL_EXPORTER_OTLP_TIMEOUT",
            ):
                raw_t = os.environ.get(t_key)
                if raw_t is not None:
                    try:
                        float(raw_t)
                    except ValueError:
                        saved[t_key] = os.environ.pop(t_key)
        yield
    finally:
        for key, val in saved.items():
            os.environ[key] = val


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


def _resolve_batch_processor_kwargs(
    *,
    env_prefix: str,
    default_schedule_delay_ms: int,
    explicit_queue_size: int | None,
    explicit_batch_size: int | None,
    explicit_schedule_delay_ms: int | float | None,
    explicit_export_timeout_ms: int | float | None,
) -> dict[str, Any]:
    """Resolve and clamp batch processor settings from explicit args and OTEL_* env vars."""
    user_queue = explicit_queue_size
    if user_queue is None:
        user_queue = _parse_positive_int(
            os.environ.get(f"{env_prefix}_MAX_QUEUE_SIZE"),
            name=f"{env_prefix}_MAX_QUEUE_SIZE",
        )

    user_batch = explicit_batch_size
    if user_batch is None:
        user_batch = _parse_positive_int(
            os.environ.get(f"{env_prefix}_MAX_EXPORT_BATCH_SIZE"),
            name=f"{env_prefix}_MAX_EXPORT_BATCH_SIZE",
        )

    if user_queue is not None and user_batch is not None:
        resolved_queue_size = user_queue
        if user_batch > user_queue:
            logger.warning(
                "max_export_batch_size (%d) exceeds max_queue_size (%d); clamping max_export_batch_size to %d.",
                user_batch,
                user_queue,
                user_queue,
            )
            resolved_batch_size = user_queue
        else:
            resolved_batch_size = user_batch
    elif user_queue is not None:
        resolved_queue_size = user_queue
        resolved_batch_size = min(64, user_queue)
    elif user_batch is not None:
        resolved_batch_size = user_batch
        resolved_queue_size = max(2048, user_batch)
    else:
        resolved_queue_size = 2048
        resolved_batch_size = 64

    resolved_schedule_delay: int | float | None = explicit_schedule_delay_ms
    if resolved_schedule_delay is None:
        resolved_schedule_delay = _parse_positive_number(
            os.environ.get(f"{env_prefix}_SCHEDULE_DELAY"),
            name=f"{env_prefix}_SCHEDULE_DELAY",
            scale_to_sec=1e-3,
        )
    if resolved_schedule_delay is None:
        resolved_schedule_delay = default_schedule_delay_ms

    resolved_export_timeout: int | float | None = explicit_export_timeout_ms
    if resolved_export_timeout is None:
        resolved_export_timeout = _parse_positive_number(
            os.environ.get(f"{env_prefix}_EXPORT_TIMEOUT"),
            name=f"{env_prefix}_EXPORT_TIMEOUT",
            scale_to_sec=1e-3,
        )
    if resolved_export_timeout is None:
        resolved_export_timeout = 30000

    return {
        "max_queue_size": resolved_queue_size,
        "schedule_delay_millis": resolved_schedule_delay,
        "max_export_batch_size": resolved_batch_size,
        "export_timeout_millis": resolved_export_timeout,
    }
