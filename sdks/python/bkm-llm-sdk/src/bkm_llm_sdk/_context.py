"""Sync/async trace_context manager for identity and business-attribute propagation."""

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

_TRACE_CONTEXT_TOKENS: ContextVar[dict[int, tuple[object | None, ...]] | None] = (
    ContextVar("_TRACE_CONTEXT_TOKENS", default=None)
)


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
        try:
            self._as_baggage = bool(as_baggage)
        except Exception:
            self._as_baggage = True

    def __enter__(self) -> _TraceContext:
        token: object | None = None
        local_attrs = dict(self._attributes)
        if self._conversation_id is not None:
            local_attrs["gen_ai.conversation.id"] = self._conversation_id
        if self._user_id is not None:
            local_attrs["user.id"] = self._user_id

        if local_attrs:
            try:
                ctx = otel_context.get_current()
                ctx = _merge_context_attributes(ctx, local_attrs)
                if self._as_baggage:
                    baggage_conv_id = local_attrs.get("gen_ai.conversation.id")
                    if isinstance(baggage_conv_id, str) and baggage_conv_id:
                        ctx = baggage.set_baggage(
                            "gen_ai.conversation.id", baggage_conv_id, context=ctx
                        )
                        ctx = baggage.set_baggage(
                            "gen_ai.session.id", baggage_conv_id, context=ctx
                        )
                    baggage_user_id = local_attrs.get("user.id")
                    if isinstance(baggage_user_id, str) and baggage_user_id:
                        ctx = baggage.set_baggage("user.id", baggage_user_id, context=ctx)
                token = otel_context.attach(ctx)
            except Exception as exc:
                logger.debug("Failed to attach trace_context attributes: %s", exc)
                token = None
        stacks = _TRACE_CONTEXT_TOKENS.get()
        key = id(self)
        next_stacks = dict(stacks) if stacks else {}
        next_stacks[key] = (*next_stacks.get(key, ()), token)
        _TRACE_CONTEXT_TOKENS.set(next_stacks)
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> Literal[False]:
        stacks = _TRACE_CONTEXT_TOKENS.get()
        key = id(self)
        stack = stacks.get(key, ()) if stacks else ()
        token = stack[-1] if stack else None
        if stacks and key in stacks:
            next_stacks = dict(stacks)
            if len(stack) > 1:
                next_stacks[key] = stack[:-1]
            else:
                next_stacks.pop(key, None)
            _TRACE_CONTEXT_TOKENS.set(next_stacks or None)
        if token is not None:
            try:
                otel_context.detach(token)  # type: ignore[arg-type]
            except Exception as exc:
                logger.debug("Failed to detach trace_context attributes: %s", exc)
        return False

    async def __aenter__(self) -> _TraceContext:
        return self.__enter__()

    async def __aexit__(
        self, exc_type: Any, exc_val: Any, exc_tb: Any
    ) -> Literal[False]:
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
