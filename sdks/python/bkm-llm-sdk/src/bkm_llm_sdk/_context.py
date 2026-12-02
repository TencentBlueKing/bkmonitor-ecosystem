# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""Sync/async trace_context manager for identity and business-attribute propagation."""
# pylint: disable=broad-except

from __future__ import annotations

import logging
from collections.abc import Mapping
from contextvars import ContextVar
from typing import Any, Literal

from opentelemetry import baggage
from opentelemetry import context as otel_context

from .decorators._state import (
    IdentityValue,
    _clean_identity_str,
    _merge_context_attributes,
    _sanitize_context_attributes,
)

logger = logging.getLogger("bkm_llm_sdk.sdk")
_TRACE_CTX_TOKENS: ContextVar[tuple[object | None, ...]] = ContextVar("bkm_trace_ctx_tokens", default=())


class _TraceContext:
    """Dual sync/async context manager binding identity and business attributes to OTel context."""

    def __init__(
        self,
        *,
        session_id: IdentityValue = None,
        user_id: IdentityValue = None,
        attributes: Mapping[str, Any] | None = None,
        as_baggage: bool = True,
    ) -> None:
        self._conversation_id = _clean_identity_str(session_id)
        self._user_id = _clean_identity_str(user_id)
        self._attributes = _sanitize_context_attributes(attributes)
        self._as_baggage = bool(as_baggage)

    def __enter__(self) -> _TraceContext:
        token: object | None = None
        local_attrs = dict(self._attributes)
        if self._conversation_id is not None:
            local_attrs["gen_ai.conversation.id"] = self._conversation_id
        if self._user_id is not None:
            local_attrs["user.id"] = self._user_id

        if local_attrs:
            try:
                ctx = _merge_context_attributes(otel_context.get_current(), local_attrs)
                if self._as_baggage:
                    conv_id = local_attrs.get("gen_ai.conversation.id")
                    if isinstance(conv_id, str) and conv_id:
                        ctx = baggage.set_baggage("gen_ai.conversation.id", conv_id, context=ctx)
                        ctx = baggage.set_baggage("gen_ai.session.id", conv_id, context=ctx)
                    uid = local_attrs.get("user.id")
                    if isinstance(uid, str) and uid:
                        ctx = baggage.set_baggage("user.id", uid, context=ctx)
                token = otel_context.attach(ctx)
            except Exception as exc:
                logger.debug("Failed to attach trace_context attributes: %s", exc)
        _TRACE_CTX_TOKENS.set((*_TRACE_CTX_TOKENS.get(), token))
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> Literal[False]:
        stack = _TRACE_CTX_TOKENS.get()
        if not stack:
            return False
        token = stack[-1]
        _TRACE_CTX_TOKENS.set(stack[:-1])
        if token is not None:
            try:
                otel_context.detach(token)  # type: ignore[arg-type]
            except Exception as exc:
                logger.debug("Failed to detach trace_context attributes: %s", exc)
        return False

    async def __aenter__(self) -> _TraceContext:
        return self.__enter__()

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> Literal[False]:
        return self.__exit__(exc_type, exc_val, exc_tb)


def trace_context(
    *,
    session_id: IdentityValue = None,
    user_id: IdentityValue = None,
    attributes: Mapping[str, Any] | None = None,
    as_baggage: bool = True,
) -> _TraceContext:
    """Bind identity and custom attributes to OTel context (and optionally W3C Baggage) for sync/async scopes."""
    return _TraceContext(
        session_id=session_id,
        user_id=user_id,
        attributes=attributes,
        as_baggage=as_baggage,
    )
