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
        clean_conv = _clean_identity_str(session_id)
        if clean_conv is not None:
            target.set_attribute("gen_ai.conversation.id", clean_conv)
            marked.append("session_id")
        clean_uid = _clean_identity_str(user_id)
        if clean_uid is not None:
            target.set_attribute("user.id", clean_uid)
            marked.append("user_id")
        capture = _state._should_capture_content()
        if input_data is not None:
            marked.append("input")
            if capture:
                target.set_attribute("gen_ai.input.messages", _format_parts_messages("user", input_data))
        if output_data is not None:
            marked.append("output")
            if capture:
                target.set_attribute("gen_ai.output.messages", _format_parts_messages("assistant", output_data))
        if marked:
            _mark_annotated_fields(target, *marked)
        if isinstance(tags, Mapping):
            for k, v in tags.items():
                if isinstance(k, str) and k and v is not None:
                    target.set_attribute(k, v if isinstance(v, (bool, int, float, str)) else _safe_json(v))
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


def _make_decorator(
    operation: str,
    *,
    name: str | None = None,
    model: str | None = None,
    provider: str | None = None,
    session_id: IdentityValue = None,
    user_id: IdentityValue = None,
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    clean_conversation_id = _clean_identity_str(session_id)
    clean_user_id = _clean_identity_str(user_id)

    def decorator(func: Callable[P, R]) -> Callable[P, R]:
        target_name = str(name or getattr(func, "__name__", type(func).__name__))
        default_span_name = (
            f"{operation} {model or target_name}"
            if operation in {"chat", "embeddings"}
            else f"{operation} {target_name}"
        )

        try:
            parsed_sig = inspect.signature(func)
            sig: inspect.Signature | None = parsed_sig
            first = next(iter(parsed_sig.parameters.values()), None)
            strip_param = first.name if (first is not None and first.name in {"self", "cls"}) else None
            var_pos = next(
                (p.name for p in parsed_sig.parameters.values() if p.kind == inspect.Parameter.VAR_POSITIONAL), None
            )
        except Exception:
            sig, strip_param, var_pos = None, None, "args"

        tool_id_params = (
            tuple(p for p in _TOOL_CALL_ID_PARAMS if p in sig.parameters)
            if (operation == "execute_tool" and sig is not None)
            else ()
        )

        def _start_call(
            args: tuple[Any, ...], kwargs: dict[str, Any]
        ) -> tuple[ExtendedTelemetryHandler | None, Any, Span | None, Any, object | None, bool] | None:
            try:
                parent_ctx = _build_parent_context(clean_conversation_id, clean_user_id)
                capture = _state._should_capture_content()
                needs_args = capture or (operation in {"chat", "embeddings"} and not model) or bool(tool_id_params)
                bound = _bind_args(sig, strip_param, args, kwargs) if needs_args else {}

                tool_call_id: str | None = None
                if tool_id_params:
                    for p in tool_id_params:
                        if bound.get(p) not in (None, ""):
                            tool_call_id = str(bound[p])
                            break
                    bound = {k: v for k, v in bound.items() if k not in tool_id_params}

                extra_attrs: dict[str, Any] = {"user.id": clean_user_id} if clean_user_id is not None else {}

                if operation == "chat":
                    handler = _get_handler()
                    inv = LLMInvocation(request_model=model, provider=provider, attributes=extra_attrs)
                    _populate_llm_input(inv, bound, capture_content=capture)
                    backfill = not bool(inv.request_model)
                    if backfill:
                        inv.request_model = target_name
                    handler.start_llm(inv, context=parent_ctx)
                    return handler, inv, inv.span, context.get_current(), None, backfill

                if operation == "invoke_agent":
                    handler = _get_handler()
                    in_msgs, sys_parts = (
                        _to_input_messages(_select_agent_input(bound, var_pos_param=var_pos)) if capture else ([], [])
                    )
                    inv_ag = InvokeAgentInvocation(
                        provider=provider or "",
                        agent_name=target_name,
                        input_messages=in_msgs,
                        system_instruction=sys_parts,
                        attributes=extra_attrs,
                    )
                    handler.start_invoke_agent(inv_ag, context=parent_ctx)
                    return handler, inv_ag, inv_ag.span, context.get_current(), None, False

                if operation == "execute_tool":
                    handler = _get_handler()
                    inv_tl = ExecuteToolInvocation(
                        tool_name=target_name,
                        tool_type="function",
                        tool_call_id=tool_call_id,
                        tool_call_arguments=_safe_json(bound) if capture else None,
                        attributes=extra_attrs,
                    )
                    handler.start_execute_tool(inv_tl, context=parent_ctx)
                    return handler, inv_tl, inv_tl.span, context.get_current(), None, False

                if operation == "embeddings":
                    handler = _get_handler()
                    explicit_model = model or (str(bound.get("model")) if bound.get("model") else None)
                    inv_emb = EmbeddingInvocation(
                        request_model=explicit_model or target_name, provider=provider, attributes=extra_attrs
                    )
                    handler.start_embedding(inv_emb, context=parent_ctx)
                    return handler, inv_emb, inv_emb.span, context.get_current(), None, not bool(explicit_model)

                # Generic span for invoke_workflow (@chain) and task (@task)
                raw_in = (
                    (_select_agent_input(bound, var_pos_param=var_pos) if operation == "invoke_workflow" else bound)
                    if capture
                    else None
                )
                in_msg_json = _format_parts_messages("user", raw_in) if raw_in is not None else None
                span = trace.get_tracer(_TRACER_NAME).start_span(default_span_name, context=parent_ctx)
                ctx_with_span = trace.set_span_in_context(span, parent_ctx)
                if span.is_recording():
                    span.set_attribute("gen_ai.operation.name", operation)
                    if clean_conversation_id is not None:
                        span.set_attribute("gen_ai.conversation.id", clean_conversation_id)
                    if clean_user_id is not None:
                        span.set_attribute("user.id", clean_user_id)
                    if operation == "invoke_workflow":
                        span.set_attribute("gen_ai.workflow.name", target_name)
                    if in_msg_json is not None:
                        span.set_attribute("gen_ai.input.messages", in_msg_json)
                return None, None, span, ctx_with_span, context.attach(ctx_with_span), False
            except Exception as exc:
                logger.debug("Failed to start %s span: %s", operation, exc)
                return None

        def _finish_ok(
            handler: ExtendedTelemetryHandler | None,
            inv: Any,
            span: Span | None,
            tok: object | None,
            result: Any,
            *,
            backfill_model: bool = False,
        ) -> Any:
            try:
                if handler is not None and inv is not None:
                    capture = _state._should_capture_content()
                    annotated = _consume_annotated_fields(span) if span is not None else set()
                    _clear_annotated_inputs(inv, annotated)
                    skip_out = "output" in annotated
                    if operation == "chat":
                        _populate_llm_output(
                            inv,
                            result,
                            capture_content=(capture and not skip_out),
                            backfill_request_model=backfill_model,
                        )
                        handler.stop_llm(inv)
                    elif operation == "invoke_agent":
                        if capture and not skip_out and result is not None:
                            inv.output_messages = _to_output_messages(result)
                        handler.stop_invoke_agent(inv)
                    elif operation == "execute_tool":
                        if capture and not skip_out and result is not None:
                            inv.tool_call_result = result if isinstance(result, str) else _safe_json(result)
                        handler.stop_execute_tool(inv)
                    elif operation == "embeddings":
                        _populate_embedding_output(inv, result, backfill_request_model=backfill_model)
                        handler.stop_embedding(inv)
                elif span is not None:
                    try:
                        if span.is_recording():
                            annotated = _consume_annotated_fields(span)
                            if _state._should_capture_content() and result is not None and "output" not in annotated:
                                span.set_attribute(
                                    "gen_ai.output.messages", _format_parts_messages("assistant", result)
                                )
                    finally:
                        _detach(tok)
                        span.end()
            except Exception as exc:
                logger.debug("Failed to finalize %s span: %s", operation, exc)
                _detach(getattr(inv, "context_token", None) if inv is not None else tok)
                if span is not None and span.is_recording():
                    try:
                        span.end()
                    except Exception:
                        pass
            return result

        def _finish_err(
            handler: ExtendedTelemetryHandler | None,
            inv: Any,
            span: Span | None,
            tok: object | None,
            exc: BaseException,
        ) -> None:
            try:
                annotated = _consume_annotated_fields(span) if span is not None else set()
                if handler is not None and inv is not None:
                    _clear_annotated_inputs(inv, annotated)
                    if span is not None and span.is_recording() and isinstance(exc, Exception):
                        span.record_exception(exc)
                    err = Error(message=str(exc), type=type(exc))
                    if operation == "chat":
                        handler.fail_llm(inv, err)
                    elif operation == "invoke_agent":
                        handler.fail_invoke_agent(inv, err)
                    elif operation == "execute_tool":
                        handler.fail_execute_tool(inv, err)
                    elif operation == "embeddings":
                        handler.fail_embedding(inv, err)
                elif span is not None:
                    if span.is_recording():
                        if isinstance(exc, Exception):
                            span.record_exception(exc)
                        span.set_status(Status(StatusCode.ERROR, str(exc)))
                        span.set_attribute("error.type", type(exc).__qualname__)
                    _detach(tok)
                    span.end()
            except Exception as err_exc:
                logger.debug("Failed to record error on %s span: %s", operation, err_exc)
                _detach(getattr(inv, "context_token", None) if inv is not None else tok)
                if span is not None and span.is_recording():
                    try:
                        span.end()
                    except Exception:
                        pass

        def _detach_gen_start(
            handler: ExtendedTelemetryHandler | None, inv: Any, tok: object | None
        ) -> tuple[bool, int]:
            if handler is not None and inv is not None:
                if operation == "chat":
                    handler.detach_llm_context(inv)
                else:
                    _detach(inv.context_token)
                    inv.context_token = None
            else:
                _detach(tok)
            capture = _state._should_capture_content()
            return capture, (_state._max_stream_capture_chars() if capture else 0)

        def _capture_chunk(inv: Any, chunk: Any, capture: bool, chunks: list[Any], chars: int, max_chars: int) -> int:
            try:
                if (
                    operation == "chat"
                    and inv is not None
                    and inv.monotonic_first_token_s is None
                    and chunk is not None
                    and chunk != ""
                ):
                    inv.monotonic_first_token_s = timeit.default_timer()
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
                logger.debug("Failed to capture %s stream chunk: %s", operation, exc)
            return chars

        def _finalize_gen(
            handler: ExtendedTelemetryHandler | None,
            inv: Any,
            span: Span | None,
            ctx_with_span: Any,
            err: BaseException | None,
            capture: bool,
            chunks: list[Any],
            backfill_model: bool,
        ) -> None:
            if handler is not None and inv is not None and operation != "chat":
                inv.context_token = context.attach(ctx_with_span)
            if err is not None:
                _finish_err(handler, inv, span, None, err)
                return
            final_val: Any = (
                ("".join(chunks) if chunks and all(isinstance(c, str) for c in chunks) else chunks) if capture else None
            )
            _finish_ok(handler, inv, span, None, final_val, backfill_model=backfill_model)

        if inspect.isasyncgenfunction(func):

            @functools.wraps(func)
            async def async_gen_wrapper(*args: P.args, **kwargs: P.kwargs) -> AsyncIterator[Any]:
                started = _start_call(args, kwargs)
                if started is None:
                    async for item in func(*args, **kwargs):
                        yield item
                    return
                handler, inv, span, ctx_with_span, tok, backfill = started
                capture, max_chars = _detach_gen_start(handler, inv, tok)
                chunks: list[Any] = []
                chars, err, it = 0, None, None
                try:
                    step_tok = context.attach(ctx_with_span)
                    try:
                        it = func(*args, **kwargs)
                    finally:
                        _detach(step_tok)
                    while True:
                        step_tok = context.attach(ctx_with_span)
                        try:
                            chunk = await anext(it)
                        except StopAsyncIteration:
                            break
                        finally:
                            _detach(step_tok)
                        chars = _capture_chunk(inv, chunk, capture, chunks, chars, max_chars)
                        yield chunk
                except GeneratorExit:
                    if it is not None and callable(getattr(it, "aclose", None)):
                        step_tok = context.attach(ctx_with_span)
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
                    _finalize_gen(handler, inv, span, ctx_with_span, err, capture, chunks, backfill)

            return async_gen_wrapper  # type: ignore[return-value]

        if inspect.isgeneratorfunction(func):

            @functools.wraps(func)
            def sync_gen_wrapper(*args: P.args, **kwargs: P.kwargs) -> Iterator[Any]:
                started = _start_call(args, kwargs)
                if started is None:
                    yield from func(*args, **kwargs)
                    return
                handler, inv, span, ctx_with_span, tok, backfill = started
                capture, max_chars = _detach_gen_start(handler, inv, tok)
                chunks: list[Any] = []
                chars, err, it = 0, None, None
                try:
                    step_tok = context.attach(ctx_with_span)
                    try:
                        it = func(*args, **kwargs)
                    finally:
                        _detach(step_tok)
                    while True:
                        step_tok = context.attach(ctx_with_span)
                        try:
                            chunk = next(it)
                        except StopIteration:
                            break
                        finally:
                            _detach(step_tok)
                        chars = _capture_chunk(inv, chunk, capture, chunks, chars, max_chars)
                        yield chunk
                except GeneratorExit:
                    if it is not None and callable(getattr(it, "close", None)):
                        step_tok = context.attach(ctx_with_span)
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
                    _finalize_gen(handler, inv, span, ctx_with_span, err, capture, chunks, backfill)

            return sync_gen_wrapper  # type: ignore[return-value]

        if inspect.iscoroutinefunction(func):

            @functools.wraps(func)
            async def async_wrapper(*args: P.args, **kwargs: P.kwargs) -> Any:
                started = _start_call(args, kwargs)
                if started is None:
                    return await func(*args, **kwargs)
                handler, inv, span, _, tok, backfill = started
                try:
                    result = await func(*args, **kwargs)
                except BaseException as exc:
                    _finish_err(handler, inv, span, tok, exc)
                    raise
                return _finish_ok(handler, inv, span, tok, result, backfill_model=backfill)

            return async_wrapper  # type: ignore[return-value]

        @functools.wraps(func)
        def sync_wrapper(*args: P.args, **kwargs: P.kwargs) -> Any:
            started = _start_call(args, kwargs)
            if started is None:
                return func(*args, **kwargs)
            handler, inv, span, _, tok, backfill = started
            try:
                result = func(*args, **kwargs)
            except BaseException as exc:
                _finish_err(handler, inv, span, tok, exc)
                raise
            return _finish_ok(handler, inv, span, tok, result, backfill_model=backfill)

        return sync_wrapper

    return decorator
