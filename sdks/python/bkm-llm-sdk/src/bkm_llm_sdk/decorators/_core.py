"""Decorator wrapper engine delegating GenAI lifecycle to LoongSuite ExtendedTelemetryHandler."""

from __future__ import annotations

import functools
import inspect
import logging
import threading
import time
import weakref
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from typing import Any, ParamSpec, TypeVar

from opentelemetry import _logs, baggage, context, metrics, trace
from opentelemetry.trace import Span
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
    _bind_precomputed,
    _format_parts_messages,
    _populate_embedding_invocation_output,
    _populate_llm_invocation_input,
    _populate_llm_invocation_output,
    _select_agent_input,
    _to_input_messages,
    _to_output_messages,
)
from ._state import (
    _TRACER_NAME,
    IdentityValue,
    _clean_identity_str,
    _consume_annotated_fields,
    _drain_deferred_finalizers,
    _enqueue_deferred_callable,
    _extract_attr,
    _is_in_gc_or_reentrant_export,
    _mark_annotated_fields,
    _merge_context_attributes,
    _safe_detach,
    _safe_end_span,
    _safe_json,
    _safe_record_error,
    _safe_str,
)
from ._streams import (
    _AsyncLLMStreamProxy,
    _DualLLMStreamProxy,
    _is_llm_stream,
    _StreamAccumulator,
    _SyncLLMStreamProxy,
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
    tp = trace.get_tracer_provider()
    mp = metrics.get_meter_provider()
    lp = _logs.get_logger_provider()
    with _HANDLER_LOCK:
        if (
            _CACHED_HANDLER is not None
            and _CACHED_PROVIDERS is not None
            and _CACHED_PROVIDERS[0] is tp
            and _CACHED_PROVIDERS[1] is mp
            and _CACHED_PROVIDERS[2] is lp
        ):
            return _CACHED_HANDLER
        handler = ExtendedTelemetryHandler(
            tracer_provider=tp,
            meter_provider=mp,
            logger_provider=lp,
        )
        _CACHED_PROVIDERS = (tp, mp, lp)
        _CACHED_HANDLER = handler
        return handler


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
                if not isinstance(k, str) or not k or v is None:
                    continue
                try:
                    if isinstance(v, (bool, int, float, str)):
                        target.set_attribute(k, v)
                    else:
                        target.set_attribute(k, _safe_json(v))
                except Exception as exc:
                    logger.debug("annotate() skipped tag %r: %s", k, exc)
    except Exception as exc:
        logger.debug("annotate() failed open: %s", exc)


def _build_parent_context(
    clean_conversation_id: str | None,
    clean_user_id: str | None,
) -> Any:
    parent_ctx = context.get_current()
    ctx_attrs: dict[str, str] = {}
    if clean_conversation_id is not None:
        parent_ctx = baggage.set_baggage("gen_ai.conversation.id", clean_conversation_id, context=parent_ctx)
        parent_ctx = baggage.set_baggage("gen_ai.session.id", clean_conversation_id, context=parent_ctx)
        ctx_attrs["gen_ai.conversation.id"] = clean_conversation_id
    if clean_user_id is not None:
        parent_ctx = baggage.set_baggage("user.id", clean_user_id, context=parent_ctx)
        ctx_attrs["user.id"] = clean_user_id
    if ctx_attrs:
        parent_ctx = _merge_context_attributes(parent_ctx, ctx_attrs)
    return parent_ctx


def _wrap_llm_stream(
    handler: ExtendedTelemetryHandler,
    invocation: LLMInvocation,
    result: Any,
    *,
    backfill_request_model: bool = False,
) -> Any:
    handler.detach_llm_context(invocation)
    capture_stream = _state._should_capture_content()
    acc = _StreamAccumulator(
        handler,
        invocation,
        capture_content=capture_stream,
        max_chars=_state._max_stream_capture_chars() if capture_stream else 0,
        backfill_request_model=backfill_request_model,
    )
    res_cls = type(result)
    has_sync = isinstance(result, Iterator) or (
        callable(getattr(res_cls, "__enter__", None)) and callable(getattr(res_cls, "__exit__", None))
    )
    has_async = isinstance(result, AsyncIterator) or (
        callable(getattr(res_cls, "__aenter__", None)) and callable(getattr(res_cls, "__aexit__", None))
    )
    if has_sync and has_async:
        return _DualLLMStreamProxy(result, acc)
    if has_async:
        return _AsyncLLMStreamProxy(result, acc)
    return _SyncLLMStreamProxy(result, acc)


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
        is_classmethod = isinstance(func, classmethod)
        is_staticmethod = isinstance(func, staticmethod)
        raw_func: Any = getattr(func, "__func__", func) if (is_classmethod or is_staticmethod) else func
        is_callable_obj = callable(raw_func) and not inspect.isroutine(raw_func) and not inspect.isclass(raw_func)
        call_fn = getattr(type(raw_func), "__call__", None) if is_callable_obj else None  # noqa: B004

        is_async_gen = inspect.isasyncgenfunction(raw_func) or (
            call_fn is not None and inspect.isasyncgenfunction(call_fn)
        )
        is_sync_gen = inspect.isgeneratorfunction(raw_func) or (
            call_fn is not None and inspect.isgeneratorfunction(call_fn)
        )
        is_coro_fn = inspect.iscoroutinefunction(raw_func) or (
            call_fn is not None and inspect.iscoroutinefunction(call_fn)
        )

        target_name: str = str(name or getattr(raw_func, "__name__", type(raw_func).__name__))
        default_span_name = {
            "invoke_agent": f"invoke_agent {target_name}",
            "execute_tool": f"execute_tool {target_name}",
            "chat": f"chat {model}" if model else f"chat {target_name}",
            "embeddings": f"embeddings {model}" if model else f"embeddings {target_name}",
        }.get(operation, f"{operation} {target_name}")

        try:
            sig = inspect.signature(raw_func)
            precomputed_sig: inspect.Signature | None = sig
            first_param = next(iter(sig.parameters.values()), None)
            strip_param = (
                first_param.name
                if (
                    not is_staticmethod
                    and not is_callable_obj
                    and first_param is not None
                    and first_param.kind
                    in {
                        inspect.Parameter.POSITIONAL_ONLY,
                        inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    }
                    and first_param.name in {"self", "cls"}
                )
                else None
            )
            var_pos_param: str | None = next(
                (p.name for p in sig.parameters.values() if p.kind == inspect.Parameter.VAR_POSITIONAL),
                None,
            )
        except Exception:
            precomputed_sig = None
            strip_param = None
            var_pos_param = "args"

        tool_call_id_params: tuple[str, ...] = ()
        if operation == "execute_tool" and precomputed_sig is not None:
            tool_call_id_params = tuple(
                p
                for p in _TOOL_CALL_ID_PARAMS
                if p in precomputed_sig.parameters
                and precomputed_sig.parameters[p].kind
                not in {inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD}
            )

        def _extract_args(args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
            if precomputed_sig is None:
                return {"args": args, **kwargs}
            return _bind_precomputed(
                precomputed_sig,
                strip_param,
                args,
                kwargs,
                unconditional_strip=is_classmethod,
            )

        def _start_call(
            args: tuple[Any, ...],
            kwargs: dict[str, Any],
        ) -> tuple[ExtendedTelemetryHandler | None, Any, Span | None, Any, object | None, bool] | None:
            """Start a LoongSuite Invocation (or generic span for workflow/task) and attach context."""
            _drain_deferred_finalizers()
            try:
                parent_ctx = _build_parent_context(clean_conversation_id, clean_user_id)
                capture = _state._should_capture_content()
                needs_args = capture or (operation in {"chat", "embeddings"} and not model) or bool(tool_call_id_params)
                bound_args = _extract_args(args, kwargs) if needs_args else {}

                tool_call_id: str | None = None
                if tool_call_id_params:
                    for p in tool_call_id_params:
                        val = bound_args.get(p)
                        if val is not None and val != "":
                            tool_call_id = _safe_str(val)
                            break
                    bound_args = {k: v for k, v in bound_args.items() if k not in tool_call_id_params}

                extra_attrs: dict[str, Any] = {}
                if clean_user_id is not None:
                    extra_attrs["user.id"] = clean_user_id

                if operation == "chat":
                    handler = _get_handler()
                    inv = LLMInvocation(
                        request_model=model,
                        provider=provider,
                        attributes=extra_attrs,
                    )
                    _populate_llm_invocation_input(inv, bound_args, capture_content=capture)
                    backfill_model = not bool(inv.request_model)
                    if backfill_model:
                        inv.request_model = target_name
                    handler.start_llm(inv, context=parent_ctx)
                    return handler, inv, inv.span, context.get_current(), None, backfill_model

                if operation == "invoke_agent":
                    handler = _get_handler()
                    in_msgs: list[Any] = []
                    sys_parts: list[Any] = []
                    if capture:
                        raw_in = _select_agent_input(bound_args, var_pos_param=var_pos_param)
                        in_msgs, sys_parts = _to_input_messages(raw_in)
                    inv_agent = InvokeAgentInvocation(
                        provider=provider or "",
                        agent_name=target_name,
                        input_messages=in_msgs,
                        system_instruction=sys_parts,
                        attributes=extra_attrs,
                    )
                    handler.start_invoke_agent(inv_agent, context=parent_ctx)
                    return handler, inv_agent, inv_agent.span, context.get_current(), None, False

                if operation == "execute_tool":
                    handler = _get_handler()
                    inv_tool = ExecuteToolInvocation(
                        tool_name=target_name,
                        tool_type="function",
                        tool_call_id=tool_call_id,
                        tool_call_arguments=bound_args if capture else None,
                        attributes=extra_attrs,
                    )
                    handler.start_execute_tool(inv_tool, context=parent_ctx)
                    return handler, inv_tool, inv_tool.span, context.get_current(), None, False

                if operation == "embeddings":
                    handler = _get_handler()
                    explicit_emb_model = model or (str(bound_args.get("model")) if bound_args.get("model") else None)
                    backfill_model = not bool(explicit_emb_model)
                    inv_emb = EmbeddingInvocation(
                        request_model=explicit_emb_model or target_name,
                        provider=provider,
                        attributes=extra_attrs,
                    )
                    handler.start_embedding(inv_emb, context=parent_ctx)
                    return handler, inv_emb, inv_emb.span, context.get_current(), None, backfill_model

                # Generic span for invoke_workflow (@chain) and task (@task)
                tracer = trace.get_tracer(_TRACER_NAME)
                span = tracer.start_span(default_span_name, context=parent_ctx)
                ctx_with_span = trace.set_span_in_context(span, parent_ctx)
                if span.is_recording():
                    span.set_attribute("gen_ai.operation.name", operation)
                    if clean_conversation_id is not None:
                        span.set_attribute("gen_ai.conversation.id", clean_conversation_id)
                    if clean_user_id is not None:
                        span.set_attribute("user.id", clean_user_id)
                    if operation == "invoke_workflow":
                        span.set_attribute("gen_ai.workflow.name", target_name)
                    if capture:
                        raw_in = _select_agent_input(bound_args, var_pos_param=var_pos_param) if operation == "invoke_workflow" else bound_args
                        if raw_in is not None:
                            span.set_attribute("gen_ai.input.messages", _format_parts_messages("user", raw_in))
                tok = context.attach(ctx_with_span)
                return None, None, span, ctx_with_span, tok, False
            except Exception as exc:
                logger.debug("Failed to start %s span: %s", operation, exc)
                return None

        def _detach_on_error(inv: Any, tok: object | None) -> None:
            if inv is not None and getattr(inv, "context_token", None) is not None:
                _safe_detach(inv.context_token)
                inv.context_token = None
            elif tok is not None:
                _safe_detach(tok)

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
                    if operation == "chat" and _is_llm_stream(result):
                        return _wrap_llm_stream(handler, inv, result, backfill_request_model=backfill_model)
                    capture = _state._should_capture_content()
                    annotated = _consume_annotated_fields(span) if span is not None else set()
                    if "input" in annotated:
                        if hasattr(inv, "input_messages"):
                            inv.input_messages = []
                        if hasattr(inv, "system_instruction"):
                            inv.system_instruction = []
                        if hasattr(inv, "tool_call_arguments"):
                            inv.tool_call_arguments = None
                    if "user_id" in annotated and hasattr(inv, "attributes"):
                        inv.attributes.pop("user.id", None)
                    skip_output = "output" in annotated
                    if operation == "chat":
                        _populate_llm_invocation_output(
                            inv,
                            result,
                            capture_content=(capture and not skip_output),
                            backfill_request_model=backfill_model,
                        )
                        handler.stop_llm(inv)
                    elif operation == "invoke_agent":
                        if capture and not skip_output and result is not None:
                            inv.output_messages = _to_output_messages(result)
                        handler.stop_invoke_agent(inv)
                    elif operation == "execute_tool":
                        if capture and not skip_output and result is not None:
                            inv.tool_call_result = result
                        handler.stop_execute_tool(inv)
                    elif operation == "embeddings":
                        _populate_embedding_invocation_output(inv, result, backfill_request_model=backfill_model)
                        handler.stop_embedding(inv)
                elif span is not None:
                    try:
                        if span.is_recording():
                            annotated = _consume_annotated_fields(span)
                            if _state._should_capture_content() and result is not None and "output" not in annotated:
                                span.set_attribute("gen_ai.output.messages", _format_parts_messages("assistant", result))
                    finally:
                        _safe_detach(tok)
                        _safe_end_span(span)
            except Exception as exc:
                logger.debug("Failed to finalize %s span: %s", operation, exc)
                _detach_on_error(inv, tok)
                _safe_end_span(span)
            finally:
                _drain_deferred_finalizers()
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
                    if "input" in annotated:
                        if hasattr(inv, "input_messages"):
                            inv.input_messages = []
                        if hasattr(inv, "system_instruction"):
                            inv.system_instruction = []
                    if "user_id" in annotated and hasattr(inv, "attributes"):
                        inv.attributes.pop("user.id", None)
                    if span is not None and span.is_recording() and isinstance(exc, Exception):
                        span.record_exception(exc)
                    err = Error(message=_safe_str(exc), type=type(exc))
                    if operation == "chat":
                        handler.fail_llm(inv, err)
                    elif operation == "invoke_agent":
                        handler.fail_invoke_agent(inv, err)
                    elif operation == "execute_tool":
                        handler.fail_execute_tool(inv, err)
                    elif operation == "embeddings":
                        handler.fail_embedding(inv, err)
                elif span is not None:
                    _safe_record_error(span, exc)
                    _safe_detach(tok)
                    _safe_end_span(span)
            except Exception as err_exc:
                logger.debug("Failed to record error on %s span: %s", operation, err_exc)
                _detach_on_error(inv, tok)
                _safe_end_span(span)
            finally:
                _drain_deferred_finalizers()

        def _capture_gen_chunk(
            chunk: Any,
            llm_acc: _StreamAccumulator | None,
            capture: bool,
            chunks: list[Any],
            captured_chars: int,
            max_chars: int,
        ) -> int:
            if llm_acc is not None:
                try:
                    llm_acc.on_chunk(chunk)
                except Exception as exc:
                    logger.debug("Failed to process %s stream chunk: %s", operation, exc)
                return captured_chars
            if not capture or captured_chars >= max_chars:
                return captured_chars
            if isinstance(chunk, str):
                piece = chunk[: max_chars - captured_chars]
                chunks.append(piece)
                return captured_chars + len(piece)
            if len(chunks) < 256:
                chunks.append(chunk)
                return captured_chars + len(_safe_json(chunk))
            return captured_chars

        def _finalize_gen(
            handler: ExtendedTelemetryHandler | None,
            inv: Any,
            span: Span | None,
            ctx_with_span: Any,
            llm_acc: _StreamAccumulator | None,
            stream_error: BaseException | None,
            capture: bool,
            chunks: list[Any],
            *,
            backfill_model: bool = False,
        ) -> None:
            def _do_finalize() -> None:
                if llm_acc is not None:
                    llm_acc.finalize(stream_error)
                    _drain_deferred_finalizers()
                    return
                if handler is not None and inv is not None and operation != "chat":
                    inv.context_token = context.attach(ctx_with_span)
                if stream_error is not None:
                    _finish_err(handler, inv, span, None, stream_error)
                    return
                final_val: Any = None
                if capture:
                    final_val = "".join(chunks) if chunks and all(isinstance(c, str) for c in chunks) else chunks
                _finish_ok(handler, inv, span, None, final_val, backfill_model=backfill_model)

            if _is_in_gc_or_reentrant_export():
                _enqueue_deferred_callable(_do_finalize)
            else:
                _do_finalize()

        wrapped: Any
        if is_async_gen:

            @functools.wraps(raw_func)
            async def async_gen_wrapper(*args: P.args, **kwargs: P.kwargs) -> AsyncIterator[Any]:
                started = _start_call(args, kwargs)
                if started is None:
                    async for item in raw_func(*args, **kwargs):
                        yield item
                    return
                handler, inv, span, ctx_with_span, tok, backfill_model = started
                if handler is not None and inv is not None:
                    if operation == "chat":
                        handler.detach_llm_context(inv)
                    else:
                        _safe_detach(inv.context_token)
                        inv.context_token = None
                else:
                    _safe_detach(tok)

                capture = _state._should_capture_content()
                max_chars = _state._max_stream_capture_chars() if capture else 0
                llm_acc = (
                    _StreamAccumulator(
                        handler,
                        inv,
                        capture_content=capture,
                        max_chars=max_chars,
                        backfill_request_model=backfill_model,
                    )
                    if (operation == "chat" and handler is not None and inv is not None)
                    else None
                )
                chunks: list[Any] = []
                captured_chars = 0
                stream_error: BaseException | None = None
                it: Any = None
                try:
                    step_tok = context.attach(ctx_with_span)
                    try:
                        it = raw_func(*args, **kwargs)
                    finally:
                        _safe_detach(step_tok)
                    sent: Any = None
                    pending_throw: BaseException | None = None
                    while True:
                        step_tok = context.attach(ctx_with_span)
                        try:
                            if pending_throw is not None:
                                exc_to_throw, pending_throw = pending_throw, None
                                chunk = await it.athrow(exc_to_throw)
                            else:
                                chunk = await it.asend(sent)
                        except StopAsyncIteration:
                            break
                        finally:
                            _safe_detach(step_tok)
                        captured_chars = _capture_gen_chunk(chunk, llm_acc, capture, chunks, captured_chars, max_chars)
                        try:
                            sent = yield chunk
                        except GeneratorExit:
                            raise
                        except BaseException as caller_exc:
                            pending_throw = caller_exc
                except GeneratorExit:
                    if it is not None:
                        aclose_fn = _extract_attr(it, "aclose")
                        if callable(aclose_fn):
                            try:
                                await aclose_fn()
                            except BaseException as exc:
                                stream_error = exc
                                raise
                    raise
                except BaseException as exc:
                    stream_error = exc
                    if it is not None:
                        aclose_fn = _extract_attr(it, "aclose")
                        if callable(aclose_fn):
                            try:
                                await aclose_fn()
                            except Exception:
                                pass
                    raise
                finally:
                    _finalize_gen(
                        handler,
                        inv,
                        span,
                        ctx_with_span,
                        llm_acc,
                        stream_error,
                        capture,
                        chunks,
                        backfill_model=backfill_model,
                    )

            wrapped = async_gen_wrapper

        elif is_sync_gen:

            @functools.wraps(raw_func)
            def sync_gen_wrapper(*args: P.args, **kwargs: P.kwargs) -> Iterator[Any]:
                started = _start_call(args, kwargs)
                if started is None:
                    return (yield from raw_func(*args, **kwargs))
                handler, inv, span, ctx_with_span, tok, backfill_model = started
                if handler is not None and inv is not None:
                    if operation == "chat":
                        handler.detach_llm_context(inv)
                    else:
                        _safe_detach(inv.context_token)
                        inv.context_token = None
                else:
                    _safe_detach(tok)

                capture = _state._should_capture_content()
                max_chars = _state._max_stream_capture_chars() if capture else 0
                llm_acc = (
                    _StreamAccumulator(
                        handler,
                        inv,
                        capture_content=capture,
                        max_chars=max_chars,
                        backfill_request_model=backfill_model,
                    )
                    if (operation == "chat" and handler is not None and inv is not None)
                    else None
                )
                chunks: list[Any] = []
                captured_chars = 0
                stream_error: BaseException | None = None
                return_val: Any = None
                it: Any = None
                try:
                    step_tok = context.attach(ctx_with_span)
                    try:
                        it = raw_func(*args, **kwargs)
                    finally:
                        _safe_detach(step_tok)
                    sent: Any = None
                    pending_throw: BaseException | None = None
                    while True:
                        step_tok = context.attach(ctx_with_span)
                        try:
                            if pending_throw is not None:
                                exc_to_throw, pending_throw = pending_throw, None
                                chunk = it.throw(exc_to_throw)
                            else:
                                chunk = it.send(sent)
                        except StopIteration as stop_exc:
                            return_val = stop_exc.value
                            break
                        finally:
                            _safe_detach(step_tok)
                        captured_chars = _capture_gen_chunk(chunk, llm_acc, capture, chunks, captured_chars, max_chars)
                        try:
                            sent = yield chunk
                        except GeneratorExit:
                            raise
                        except BaseException as caller_exc:
                            pending_throw = caller_exc
                except GeneratorExit:
                    if it is not None:
                        close_fn = _extract_attr(it, "close")
                        if callable(close_fn):
                            try:
                                close_fn()
                            except BaseException as exc:
                                stream_error = exc
                                raise
                    raise
                except BaseException as exc:
                    stream_error = exc
                    if it is not None:
                        close_fn = _extract_attr(it, "close")
                        if callable(close_fn):
                            try:
                                close_fn()
                            except Exception:
                                pass
                    raise
                finally:
                    _finalize_gen(
                        handler,
                        inv,
                        span,
                        ctx_with_span,
                        llm_acc,
                        stream_error,
                        capture,
                        chunks,
                        backfill_model=backfill_model,
                    )
                return return_val

            wrapped = sync_gen_wrapper

        elif is_coro_fn:

            @functools.wraps(raw_func)
            async def async_wrapper(*args: P.args, **kwargs: P.kwargs) -> Any:
                started = _start_call(args, kwargs)
                if started is None:
                    return await raw_func(*args, **kwargs)
                handler, inv, span, _, tok, backfill_model = started
                try:
                    result = await raw_func(*args, **kwargs)
                except BaseException as exc:
                    _finish_err(handler, inv, span, tok, exc)
                    raise
                return _finish_ok(handler, inv, span, tok, result, backfill_model=backfill_model)

            wrapped = async_wrapper

        else:

            @functools.wraps(raw_func)
            def sync_wrapper(*args: P.args, **kwargs: P.kwargs) -> Any:
                started = _start_call(args, kwargs)
                if started is None:
                    return raw_func(*args, **kwargs)
                handler, inv, span, ctx_with_span, tok, backfill_model = started
                try:
                    result = raw_func(*args, **kwargs)
                except BaseException as exc:
                    _finish_err(handler, inv, span, tok, exc)
                    raise

                if inspect.iscoroutine(result):
                    if handler is not None and inv is not None:
                        if operation == "chat":
                            handler.detach_llm_context(inv)
                        else:
                            _safe_detach(inv.context_token)
                            inv.context_token = None
                    else:
                        _safe_detach(tok)
                    coro_done = False

                    async def _await_returned_coro() -> Any:
                        nonlocal coro_done
                        inner_tok = context.attach(ctx_with_span)
                        if handler is not None and inv is not None:
                            inv.context_token = inner_tok
                        try:
                            awaited = await result
                        except BaseException as exc:
                            coro_done = True
                            _finish_err(handler, inv, span, inner_tok if handler is None else None, exc)
                            raise
                        coro_done = True
                        return _finish_ok(
                            handler,
                            inv,
                            span,
                            inner_tok if handler is None else None,
                            awaited,
                            backfill_model=backfill_model,
                        )

                    wrapped_coro = _await_returned_coro()

                    def _finalize_unawaited() -> None:
                        if coro_done:
                            return
                        try:
                            result.close()
                        except Exception:
                            pass
                        abandoned_ns = time.time_ns()
                        if _is_in_gc_or_reentrant_export():
                            _enqueue_deferred_callable(lambda: _safe_end_span(span, end_time=abandoned_ns))
                        else:
                            _safe_end_span(span, end_time=abandoned_ns)

                    try:
                        weakref.finalize(wrapped_coro, _finalize_unawaited)
                    except Exception:
                        pass
                    return wrapped_coro

                return _finish_ok(handler, inv, span, tok, result, backfill_model=backfill_model)

            wrapped = sync_wrapper

        if is_classmethod:
            return classmethod(wrapped)  # type: ignore[return-value]
        if is_staticmethod:
            return staticmethod(wrapped)
        return wrapped

    return decorator
