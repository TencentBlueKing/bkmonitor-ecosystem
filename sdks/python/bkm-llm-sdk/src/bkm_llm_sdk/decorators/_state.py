# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""Runtime configuration, primitive helpers, and per-span annotation tracking."""
# pylint: disable=broad-except

from __future__ import annotations

import json
import os
import threading
import uuid
import weakref
from collections.abc import Mapping
from enum import Enum
from types import MappingProxyType
from typing import Any

from opentelemetry import context
from opentelemetry.trace import Span
from opentelemetry.util.genai.types import ContentCapturingMode
from opentelemetry.util.genai.utils import get_content_capturing_mode

_TRACER_NAME = "bkm_llm_sdk.decorators"
_CONTEXT_ATTRIBUTES_KEY = context.create_key("bkmonitor.llm.context_attributes")
_DEFAULT_MAX_CAPTURE_CHARS = 65536

_ANNOTATED_LOCK = threading.Lock()
_ANNOTATED_FIELDS: weakref.WeakKeyDictionary[Span, set[str]] = weakref.WeakKeyDictionary()

_RUNTIME_CAPTURE_CONTENT: bool | None = None
_RUNTIME_MAX_CAPTURE_CHARS: int | None = None

IdentityValue = str | int | uuid.UUID | None


def _merge_context_attributes(ctx: Any, attrs: Mapping[str, Any]) -> Any:
    if not attrs:
        return ctx
    prev = context.get_value(_CONTEXT_ATTRIBUTES_KEY, context=ctx)
    merged = {**(prev if isinstance(prev, Mapping) else {}), **attrs}
    return context.set_value(_CONTEXT_ATTRIBUTES_KEY, MappingProxyType(merged), context=ctx)


def _set_runtime_config(*, capture_content: bool | None = None, max_capture_chars: int | None = None) -> None:
    global _RUNTIME_CAPTURE_CONTENT, _RUNTIME_MAX_CAPTURE_CHARS
    _RUNTIME_CAPTURE_CONTENT = capture_content
    _RUNTIME_MAX_CAPTURE_CHARS = max_capture_chars


def _reset_runtime_config() -> None:
    global _RUNTIME_CAPTURE_CONTENT, _RUNTIME_MAX_CAPTURE_CHARS
    _RUNTIME_CAPTURE_CONTENT = None
    _RUNTIME_MAX_CAPTURE_CHARS = None


def _max_stream_capture_chars() -> int:
    return _RUNTIME_MAX_CAPTURE_CHARS if _RUNTIME_MAX_CAPTURE_CHARS is not None else _DEFAULT_MAX_CAPTURE_CHARS


def _should_capture_content() -> bool:
    if _RUNTIME_CAPTURE_CONTENT is not None:
        return _RUNTIME_CAPTURE_CONTENT
    if not (os.environ.get("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT") or "").strip():
        return True
    try:
        return get_content_capturing_mode() in (ContentCapturingMode.SPAN_ONLY, ContentCapturingMode.SPAN_AND_EVENT)
    except ValueError:
        return False


def _mark_annotated_fields(span: Span, *fields: str) -> None:
    if fields:
        with _ANNOTATED_LOCK:
            try:
                _ANNOTATED_FIELDS.setdefault(span, set()).update(fields)
            except TypeError:
                pass


def _consume_annotated_fields(span: Span) -> set[str]:
    with _ANNOTATED_LOCK:
        try:
            return _ANNOTATED_FIELDS.pop(span, set())
        except TypeError:
            return set()


def _safe_str(value: Any) -> str:
    try:
        return str(value)
    except Exception:
        return f"<{type(value).__name__}>"


def _safe_json(obj: Any) -> str:
    try:
        return json.dumps(obj, ensure_ascii=False, default=_safe_str)
    except Exception:
        return _safe_str(obj)


def _safe_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _enum_or_str(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, Enum):
        value = value.value
    return (value if isinstance(value, str) else str(value)) or None


def _get_field(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    try:
        return getattr(obj, key, default)
    except Exception:
        return default


def _clean_identity_str(value: IdentityValue) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        return value.strip() or None
    return str(value) if isinstance(value, int | uuid.UUID) else None


def _sanitize_context_attributes(attributes: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(attributes, Mapping):
        return {}
    clean: dict[str, Any] = {}
    for raw_key, raw_val in attributes.items():
        if not isinstance(raw_key, str):
            continue
        key = raw_key.strip()
        if not key or raw_val is None:
            continue
        try:
            if isinstance(raw_val, bool | int | float | str):
                clean[key] = raw_val
            elif isinstance(raw_val, Mapping):
                clean[key] = json.dumps(raw_val, ensure_ascii=False, separators=(",", ":"), default=_safe_str)
            elif isinstance(raw_val, list | tuple):
                clean[key] = (
                    tuple(raw_val)
                    if all(isinstance(x, bool | int | float | str) for x in raw_val)
                    else _safe_json(raw_val)
                )
            else:
                clean[key] = _safe_str(raw_val)
        except Exception:
            clean[key] = _safe_str(raw_val)
    return clean
