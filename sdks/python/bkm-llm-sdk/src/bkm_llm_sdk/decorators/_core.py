# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""Decorator wrapper engine delegating GenAI lifecycle to LoongSuite ExtendedTelemetryHandler."""

from __future__ import annotations

import functools
import inspect
import logging
import threading
import timeit
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any, ParamSpec, TypeVar

from opentelemetry import _logs, baggage, context, metrics, trace
from opentelemetry.trace import Span, Status, StatusCode
from opentelemetry.util.genai.extended_handler import ExtendedTelemetryHandler
from opentelemetry.util.genai.extended_types import (
    EmbeddingInvocation,
    ExecuteToolInvocation,
    InvokeAgentInvocation,
)
from opentelemetry.util.genai.types import Error, LLMInvocation

from . import _state
from ._messages import (
    _TOOL_CALL_ID_PARAMS,
    _bind_args,
    _format_parts_messages,
    _populate_embedding_output,
    _populate_llm_input,
    _populate_llm_output,
    _select_agent_input,
    _to_input_messages,
    _to_output_messages,
)
from ._state import (
    _TRACER_NAME,
    IdentityValue,
    _clean_identity_str,
    _consume_annotated_fields,
    _mark_annotated_fields,
    _merge_context_attributes,
    _safe_json,
)

logger = logging.getLogger("bkm_llm_sdk.decorators")

P = ParamSpec("P")
R = TypeVar("R")

_HANDLER_LOCK = threading.Lock()
_CACHED_PROVIDERS: tuple[Any, Any, Any] | None = None
_CACHED_HANDLER: ExtendedTelemetryHandler | None = None


@dataclass(frozen=True)
class _CallSpec:
    operation: str
    target_name: str
    default_span_name: str
    model: str | None
    provider: str | None
    conversation_id: str | None
    user_id: str | None
    sig: inspect.Signature | None
    strip_param: str | None
    var_pos: str | None
    tool_id_params: tuple[str, ...]


@dataclass
class _CallState:
    handler: ExtendedTelemetryHandler | None
    inv: Any
    span: Span | None
    ctx: Any
    tok: object | None
    backfill_model: bool = False


def _get_handler() -> ExtendedTelemetryHandler:
    """Return an ExtendedTelemetryHandler bound to the active global Tracer/Meter/Logger providers."""
    global _CACHED_PROVIDERS, _CACHED_HANDLER
    providers = (trace.get_tracer_provider(), metrics.get_meter_provider(), _logs.get_logger_provider())
    with _HANDLER_LOCK:
        if _CACHED_HANDLER is not None and _CACHED_PROVIDERS == providers:
            return _CACHED_HANDLER
        _CACHED_HANDLER = ExtendedTelemetryHandler(
            tracer_provider=providers[0], meter_provider=providers[1], logger_provider=providers[2]
        )
        _CACHED_PROVIDERS = providers
        return _CACHED_HANDLER


def _detach(token: object | None) -> None:
    if token is not None:
        try:
            context.detach(token)  # type: ignore[arg-type]
        except Exception:
            pass


def _end_span_safe(span: Span | None) -> None:
    if span is not None and span.is_recording():
        try:
            span.end()
        except Exception:
            pass


def _apply_tags(target: Span, tags: Mapping[str, Any] | None) -> None:
    if not isinstance(tags, Mapping):
        return
    for k, v in tags.items():
        if isinstance(k, str) and k and v is not None:
            target.set_attribute(k, v if isinstance(v, (bool, int, float, str)) else _safe_json(v))


def annotate(
    span: Span | None = None,
    *,
    input_data: Any = None,
    output_data: Any = None,
    tags: Mapping[str, Any] | None = None,
    session_id: IdentityValue = None,
    user_id: IdentityValue = None,
) -> None:
    """Attach or override input/output messages, custom tags, or identity on the active/given span."""
    try:
        target = span if span is not None else trace.get_current_span()
        if target is None or not target.is_recording():
            return
        marked: list[str] = []
        for attr_key, mark, raw in (
            ("gen_ai.conversation.id", "session_id", session_id),
            ("user.id", "user_id", user_id),
        ):
            clean = _clean_identity_str(raw)
            if clean is not None:
                target.set_attribute(attr_key, clean)
                marked.append(mark)
        capture = _state._should_capture_content()
        for attr_key, mark, role, payload in (
            ("gen_ai.input.messages", "input", "user", input_data),
            ("gen_ai.output.messages", "output", "assistant", output_data),
        ):
            if payload is not None:
                marked.append(mark)
                if capture:
                    target.set_attribute(attr_key, _format_parts_messages(role, payload))
        if marked:
            _mark_annotated_fields(target, *marked)
        _apply_tags(target, tags)
    except Exception as exc:
        logger.debug("annotate() failed open: %s", exc)


def _build_parent_context(clean_conversation_id: str | None, clean_user_id: str | None) -> Any:
    parent_ctx = context.get_current()
    ctx_attrs: dict[str, str] = {}
    if clean_conversation_id is not None:
        parent_ctx = baggage.set_baggage("gen_ai.conversation.id", clean_conversation_id, context=parent_ctx)
        parent_ctx = baggage.set_baggage("gen_ai.session.id", clean_conversation_id, context=parent_ctx)
        ctx_attrs["gen_ai.conversation.id"] = clean_conversation_id
    if clean_user_id is not None:
        parent_ctx = baggage.set_baggage("user.id", clean_user_id, context=parent_ctx)
        ctx_attrs["user.id"] = clean_user_id
    return _merge_context_attributes(parent_ctx, ctx_attrs) if ctx_attrs else parent_ctx


def _clear_annotated_inputs(inv: Any, annotated: set[str]) -> None:
    if "input" in annotated:
        if hasattr(inv, "input_messages"):
            inv.input_messages = []
        if hasattr(inv, "system_instruction"):
            inv.system_instruction = []
        if hasattr(inv, "tool_call_arguments"):
            inv.tool_call_arguments = None
    if "user_id" in annotated and hasattr(inv, "attributes"):
        inv.attributes.pop("user.id", None)


def _build_spec(
    func: Callable[..., Any],
    operation: str,
    name: str | None,
    model: str | None,
    provider: str | None,
    session_id: IdentityValue,
    user_id: IdentityValue,
) -> _CallSpec:
    target_name = str(name or getattr(func, "__name__", type(func).__name__))
    span_suffix = model or target_name if operation in {"chat", "embeddings"} else target_name
    try:
        sig: inspect.Signature | None = inspect.signature(func)
        first = next(iter(sig.parameters.values()), None)
        strip_param = first.name if (first is not None and first.name in {"self", "cls"}) else None
        var_pos = next((p.name for p in sig.parameters.values() if p.kind == inspect.Parameter.VAR_POSITIONAL), None)
    except Exception:
        sig, strip_param, var_pos = None, None, "args"
    tool_id_params = (
        tuple(p for p in _TOOL_CALL_ID_PARAMS if p in sig.parameters)
        if (operation == "execute_tool" and sig is not None)
        else ()
    )
    return _CallSpec(
        operation=operation,
        target_name=target_name,
        default_span_name=f"{operation} {span_suffix}",
        model=model,
        provider=provider,
        conversation_id=_clean_identity_str(session_id),
        user_id=_clean_identity_str(user_id),
        sig=sig,
        strip_param=strip_param,
        var_pos=var_pos,
        tool_id_params=tool_id_params,
    )


def _pop_tool_call_id(spec: _CallSpec, bound: dict[str, Any]) -> tuple[str | None, dict[str, Any]]:
    if not spec.tool_id_params:
        return None, bound
    tool_call_id = next((str(bound[p]) for p in spec.tool_id_params if bound.get(p) not in (None, "")), None)
    return tool_call_id, {k: v for k, v in bound.items() if k not in spec.tool_id_params}


def _start_handler_call(
    spec: _CallSpec,
    parent_ctx: Any,
    bound: dict[str, Any],
    capture: bool,
    extra_attrs: dict[str, Any],
) -> _CallState:
    handler = _get_handler()
    op = spec.operation
    if op == "chat":
        inv = LLMInvocation(request_model=spec.model, provider=spec.provider, attributes=extra_attrs)
        _populate_llm_input(inv, bound, capture_content=capture)
        backfill = not bool(inv.request_model)
        if backfill:
            inv.request_model = spec.target_name
        handler.start_llm(inv, context=parent_ctx)
        return _CallState(handler, inv, inv.span, context.get_current(), None, backfill)
    if op == "invoke_agent":
        in_msgs, sys_parts = (
            _to_input_messages(_select_agent_input(bound, var_pos_param=spec.var_pos)) if capture else ([], [])
        )
        inv_ag = InvokeAgentInvocation(
            provider=spec.provider or "",
            agent_name=spec.target_name,
            input_messages=in_msgs,
            system_instruction=sys_parts,
            attributes=extra_attrs,
        )
        handler.start_invoke_agent(inv_ag, context=parent_ctx)
        return _CallState(handler, inv_ag, inv_ag.span, context.get_current(), None)
    if op == "execute_tool":
        tool_call_id, cleaned_bound = _pop_tool_call_id(spec, bound)
        inv_tl = ExecuteToolInvocation(
            tool_name=spec.target_name,
            tool_type="function",
            tool_call_id=tool_call_id,
            tool_call_arguments=_safe_json(cleaned_bound) if capture else None,
            attributes=extra_attrs,
        )
        handler.start_execute_tool(inv_tl, context=parent_ctx)
        return _CallState(handler, inv_tl, inv_tl.span, context.get_current(), None)
    explicit_model = spec.model or (str(bound.get("model")) if bound.get("model") else None)
    inv_emb = EmbeddingInvocation(
        request_model=explicit_model or spec.target_name, provider=spec.provider, attributes=extra_attrs
    )
    handler.start_embedding(inv_emb, context=parent_ctx)
    return _CallState(handler, inv_emb, inv_emb.span, context.get_current(), None, not bool(explicit_model))


def _start_generic_span(spec: _CallSpec, parent_ctx: Any, bound: dict[str, Any], capture: bool) -> _CallState:
    raw_in = (
        (_select_agent_input(bound, var_pos_param=spec.var_pos) if spec.operation == "invoke_workflow" else bound)
        if capture
        else None
    )
    in_msg_json = _format_parts_messages("user", raw_in) if raw_in is not None else None
    span = trace.get_tracer(_TRACER_NAME).start_span(spec.default_span_name, context=parent_ctx)
    ctx_with_span = trace.set_span_in_context(span, parent_ctx)
    if span.is_recording():
        span.set_attribute("gen_ai.operation.name", spec.operation)
        if spec.conversation_id is not None:
            span.set_attribute("gen_ai.conversation.id", spec.conversation_id)
        if spec.user_id is not None:
            span.set_attribute("user.id", spec.user_id)
        if spec.operation == "invoke_workflow":
            span.set_attribute("gen_ai.workflow.name", spec.target_name)
        if in_msg_json is not None:
            span.set_attribute("gen_ai.input.messages", in_msg_json)
    return _CallState(None, None, span, ctx_with_span, context.attach(ctx_with_span))


def _start_call(spec: _CallSpec, args: tuple[Any, ...], kwargs: dict[str, Any]) -> _CallState | None:
    try:
        parent_ctx = _build_parent_context(spec.conversation_id, spec.user_id)
        capture = _state._should_capture_content()
        needs_args = (
            capture or (spec.operation in {"chat", "embeddings"} and not spec.model) or bool(spec.tool_id_params)
        )
        bound = _bind_args(spec.sig, spec.strip_param, args, kwargs) if needs_args else {}
        extra_attrs: dict[str, Any] = {"user.id": spec.user_id} if spec.user_id is not None else {}
        if spec.operation in {"chat", "invoke_agent", "execute_tool", "embeddings"}:
            return _start_handler_call(spec, parent_ctx, bound, capture, extra_attrs)
        return _start_generic_span(spec, parent_ctx, bound, capture)
    except Exception as exc:
        logger.debug("Failed to start %s span: %s", spec.operation, exc)
        return None


def _stop_handler_call(spec: _CallSpec, state: _CallState, result: Any) -> None:
    assert state.handler is not None
    capture = _state._should_capture_content()
    annotated = _consume_annotated_fields(state.span) if state.span is not None else set()
    _clear_annotated_inputs(state.inv, annotated)
    capture_out = capture and "output" not in annotated
    op = spec.operation
    if op == "chat":
        _populate_llm_output(
            state.inv, result, capture_content=capture_out, backfill_request_model=state.backfill_model
        )
        state.handler.stop_llm(state.inv)
    elif op == "invoke_agent":
        if capture_out and result is not None:
            state.inv.output_messages = _to_output_messages(result)
        state.handler.stop_invoke_agent(state.inv)
    elif op == "execute_tool":
        if capture_out and result is not None:
            state.inv.tool_call_result = result if isinstance(result, str) else _safe_json(result)
        state.handler.stop_execute_tool(state.inv)
    elif op == "embeddings":
        _populate_embedding_output(state.inv, result, backfill_request_model=state.backfill_model)
        state.handler.stop_embedding(state.inv)


def _finish_ok(spec: _CallSpec, state: _CallState, result: Any) -> Any:
    try:
        if state.handler is not None and state.inv is not None:
            _stop_handler_call(spec, state, result)
        elif state.span is not None:
            try:
                if state.span.is_recording():
                    annotated = _consume_annotated_fields(state.span)
                    if _state._should_capture_content() and result is not None and "output" not in annotated:
                        state.span.set_attribute("gen_ai.output.messages", _format_parts_messages("assistant", result))
            finally:
                _detach(state.tok)
                state.span.end()
    except Exception as exc:
        logger.debug("Failed to finalize %s span: %s", spec.operation, exc)
        _detach(getattr(state.inv, "context_token", None) if state.inv is not None else state.tok)
        _end_span_safe(state.span)
    return result


def _fail_handler_call(spec: _CallSpec, state: _CallState, exc: BaseException) -> None:
    assert state.handler is not None
    if state.span is not None and state.span.is_recording() and isinstance(exc, Exception):
        state.span.record_exception(exc)
    err = Error(message=str(exc), type=type(exc))
    op = spec.operation
    if op == "chat":
        state.handler.fail_llm(state.inv, err)
    elif op == "invoke_agent":
        state.handler.fail_invoke_agent(state.inv, err)
    elif op == "execute_tool":
        state.handler.fail_execute_tool(state.inv, err)
    elif op == "embeddings":
        state.handler.fail_embedding(state.inv, err)


def _finish_err(spec: _CallSpec, state: _CallState, exc: BaseException) -> None:
    try:
        annotated = _consume_annotated_fields(state.span) if state.span is not None else set()
        if state.handler is not None and state.inv is not None:
            _clear_annotated_inputs(state.inv, annotated)
            _fail_handler_call(spec, state, exc)
        elif state.span is not None:
            if state.span.is_recording():
                if isinstance(exc, Exception):
                    state.span.record_exception(exc)
                state.span.set_status(Status(StatusCode.ERROR, str(exc)))
                state.span.set_attribute("error.type", type(exc).__qualname__)
            _detach(state.tok)
            state.span.end()
    except Exception as err_exc:
        logger.debug("Failed to record error on %s span: %s", spec.operation, err_exc)
        _detach(getattr(state.inv, "context_token", None) if state.inv is not None else state.tok)
        _end_span_safe(state.span)


def _detach_gen_start(spec: _CallSpec, state: _CallState) -> tuple[bool, int]:
    if state.handler is not None and state.inv is not None:
        if spec.operation == "chat":
            state.handler.detach_llm_context(state.inv)
        else:
            _detach(state.inv.context_token)
            state.inv.context_token = None
    else:
        _detach(state.tok)
    state.tok = None
    capture = _state._should_capture_content()
    return capture, (_state._max_stream_capture_chars() if capture else 0)


def _capture_chunk(
    spec: _CallSpec, state: _CallState, chunk: Any, capture: bool, chunks: list[Any], chars: int, max_chars: int
) -> int:
    try:
        if (
            spec.operation == "chat"
            and state.inv is not None
            and state.inv.monotonic_first_token_s is None
            and chunk is not None
            and chunk != ""
        ):
            state.inv.monotonic_first_token_s = timeit.default_timer()
        if not capture or chars >= max_chars:
            return chars
        if isinstance(chunk, str):
            piece = chunk[: max_chars - chars]
            chunks.append(piece)
            return chars + len(piece)
        if len(chunks) < 256:
            chunks.append(chunk)
            return chars + len(_safe_json(chunk))
    except Exception as exc:
        logger.debug("Failed to capture %s stream chunk: %s", spec.operation, exc)
    return chars


def _finalize_gen(
    spec: _CallSpec, state: _CallState, err: BaseException | None, capture: bool, chunks: list[Any]
) -> None:
    if state.handler is not None and state.inv is not None and spec.operation != "chat":
        state.inv.context_token = context.attach(state.ctx)
    if err is not None:
        _finish_err(spec, state, err)
        return
    final_val: Any = (
        ("".join(chunks) if chunks and all(isinstance(c, str) for c in chunks) else chunks) if capture else None
    )
    _finish_ok(spec, state, final_val)


def _wrap_async_gen(func: Callable[P, R], spec: _CallSpec) -> Callable[P, R]:
    raw_func: Any = func

    @functools.wraps(func)
    async def async_gen_wrapper(*args: P.args, **kwargs: P.kwargs) -> AsyncIterator[Any]:
        state = _start_call(spec, args, kwargs)
        if state is None:
            async for item in raw_func(*args, **kwargs):
                yield item
            return
        capture, max_chars = _detach_gen_start(spec, state)
        chunks: list[Any] = []
        chars, err, it = 0, None, None
        try:
            step_tok = context.attach(state.ctx)
            try:
                it = raw_func(*args, **kwargs)
            finally:
                _detach(step_tok)
            while True:
                step_tok = context.attach(state.ctx)
                try:
                    chunk = await anext(it)
                except StopAsyncIteration:
                    break
                finally:
                    _detach(step_tok)
                chars = _capture_chunk(spec, state, chunk, capture, chunks, chars, max_chars)
                yield chunk
        except GeneratorExit:
            if it is not None and callable(getattr(it, "aclose", None)):
                step_tok = context.attach(state.ctx)
                try:
                    await it.aclose()
                except BaseException as exc:
                    err = exc
                    raise
                finally:
                    _detach(step_tok)
            raise
        except BaseException as exc:
            err = exc
            raise
        finally:
            _finalize_gen(spec, state, err, capture, chunks)

    return async_gen_wrapper  # type: ignore[return-value]


def _wrap_sync_gen(func: Callable[P, R], spec: _CallSpec) -> Callable[P, R]:
    raw_func: Any = func

    @functools.wraps(func)
    def sync_gen_wrapper(*args: P.args, **kwargs: P.kwargs) -> Iterator[Any]:
        state = _start_call(spec, args, kwargs)
        if state is None:
            yield from raw_func(*args, **kwargs)
            return
        capture, max_chars = _detach_gen_start(spec, state)
        chunks: list[Any] = []
        chars, err, it = 0, None, None
        try:
            step_tok = context.attach(state.ctx)
            try:
                it = raw_func(*args, **kwargs)
            finally:
                _detach(step_tok)
            while True:
                step_tok = context.attach(state.ctx)
                try:
                    chunk = next(it)
                except StopIteration:
                    break
                finally:
                    _detach(step_tok)
                chars = _capture_chunk(spec, state, chunk, capture, chunks, chars, max_chars)
                yield chunk
        except GeneratorExit:
            if it is not None and callable(getattr(it, "close", None)):
                step_tok = context.attach(state.ctx)
                try:
                    it.close()
                except BaseException as exc:
                    err = exc
                    raise
                finally:
                    _detach(step_tok)
            raise
        except BaseException as exc:
            err = exc
            raise
        finally:
            _finalize_gen(spec, state, err, capture, chunks)

    return sync_gen_wrapper  # type: ignore[return-value]


def _wrap_async(func: Callable[P, R], spec: _CallSpec) -> Callable[P, R]:
    raw_func: Any = func

    @functools.wraps(func)
    async def async_wrapper(*args: P.args, **kwargs: P.kwargs) -> Any:
        state = _start_call(spec, args, kwargs)
        if state is None:
            return await raw_func(*args, **kwargs)
        try:
            result = await raw_func(*args, **kwargs)
        except BaseException as exc:
            _finish_err(spec, state, exc)
            raise
        return _finish_ok(spec, state, result)

    return async_wrapper  # type: ignore[return-value]


def _wrap_sync(func: Callable[P, R], spec: _CallSpec) -> Callable[P, R]:
    @functools.wraps(func)
    def sync_wrapper(*args: P.args, **kwargs: P.kwargs) -> Any:
        state = _start_call(spec, args, kwargs)
        if state is None:
            return func(*args, **kwargs)
        try:
            result = func(*args, **kwargs)
        except BaseException as exc:
            _finish_err(spec, state, exc)
            raise
        return _finish_ok(spec, state, result)

    return sync_wrapper


def _make_decorator(
    operation: str,
    *,
    name: str | None = None,
    model: str | None = None,
    provider: str | None = None,
    session_id: IdentityValue = None,
    user_id: IdentityValue = None,
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    def decorator(func: Callable[P, R]) -> Callable[P, R]:
        spec = _build_spec(func, operation, name, model, provider, session_id, user_id)
        if inspect.isasyncgenfunction(func):
            return _wrap_async_gen(func, spec)
        if inspect.isgeneratorfunction(func):
            return _wrap_sync_gen(func, spec)
        if inspect.iscoroutinefunction(func):
            return _wrap_async(func, spec)
        return _wrap_sync(func, spec)

    return decorator
