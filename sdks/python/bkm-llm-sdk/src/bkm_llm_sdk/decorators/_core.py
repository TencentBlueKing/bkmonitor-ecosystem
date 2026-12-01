"""Core decorator wrapper engine and manual span annotation helper."""

from __future__ import annotations

import functools
import inspect
import logging
import time
import weakref
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from typing import Any, ParamSpec, TypeVar

from opentelemetry import baggage, context, trace
from opentelemetry.trace import Span

from ._messages import (
    _bind_precomputed,
    _format_parts_messages,
    _populate_agent_input,
    _populate_embedding_output,
    _populate_llm_input,
    _populate_llm_output,
)
from ._state import (
    _TRACER_NAME,
    IdentityValue,
    _clean_identity_str,
    _consume_output_annotated,
    _drain_deferred_finalizers,
    _enqueue_deferred_callable,
    _extract_attr,
    _is_in_gc_or_reentrant_export,
    _mark_output_annotated,
    _merge_context_attributes,
    _safe_detach,
    _safe_end_span,
    _safe_json,
    _safe_record_error,
    _safe_str,
    get_max_stream_capture_chars,
    get_should_capture_content,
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

_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1

# Conventional parameter names carrying the model-returned tool call ID, in priority order.
_TOOL_CALL_ID_PARAMS: tuple[str, ...] = ("tool_call_id", "call_id")


def annotate(
    *,
    span: Span | None = None,
    input_data: Any = None,
    output_data: Any = None,
    tags: Mapping[str, Any] | None = None,
    session_id: IdentityValue = None,
    user_id: IdentityValue = None,
) -> None:
    """Attach custom input/output payloads, identity attributes, or tags to the active (or given) Span."""
    try:
        _drain_deferred_finalizers()
        try:
            target = span if span is not None else trace.get_current_span()
            if target is None or not target.is_recording():
                return
        except Exception as exc:
            logger.debug("Failed to locate active span for annotate(): %s", exc)
            return

        clean_conversation_id = _clean_identity_str(session_id)
        if clean_conversation_id is not None:
            try:
                target.set_attribute("gen_ai.conversation.id", clean_conversation_id)
            except Exception as exc:
                logger.debug("Failed to annotate session_id: %s", exc)

        clean_user_id = _clean_identity_str(user_id)
        if clean_user_id is not None:
            try:
                target.set_attribute("user.id", clean_user_id)
            except Exception as exc:
                logger.debug("Failed to annotate user_id: %s", exc)

        if output_data is not None:
            try:
                _mark_output_annotated(target)
            except Exception as exc:
                logger.debug("Failed to mark span output as annotated: %s", exc)

        try:
            capture = get_should_capture_content()
        except Exception:
            capture = False

        if capture and input_data is not None:
            try:
                target.set_attribute("gen_ai.input.messages", _format_parts_messages("user", input_data))
            except Exception as exc:
                logger.debug("Failed to annotate span input: %s", exc)

        if capture and output_data is not None:
            try:
                target.set_attribute("gen_ai.output.messages", _format_parts_messages("assistant", output_data))
            except Exception as exc:
                logger.debug("Failed to annotate span output: %s", exc)

        if tags is not None:
            try:
                if isinstance(tags, Mapping) or callable(getattr(tags, "items", None)):
                    tag_items = list(tags.items())
                elif not isinstance(tags, (str, bytes, bytearray)):
                    tag_items = []
                    for pair in tags:
                        if isinstance(pair, (str, bytes, bytearray)):
                            raise TypeError("string is not a (key, value) tag pair")
                        k, v = pair
                        tag_items.append((k, v))
                else:
                    return
            except Exception as exc:
                logger.debug("Failed to iterate annotate tags: %s", exc)
                return
            for key, value in tag_items:
                if value is None:
                    continue
                try:
                    if isinstance(value, int) and not isinstance(value, bool):
                        attr_val: Any = value if (_INT64_MIN <= value <= _INT64_MAX) else _safe_str(value)
                    elif isinstance(value, (bool, float, str)):
                        attr_val = value
                    else:
                        attr_val = _safe_json(value)
                    target.set_attribute(_safe_str(key), attr_val)
                except Exception as exc:
                    logger.debug("Failed to set annotate tag %s: %s", _safe_str(key), exc)
    except Exception as exc:
        logger.debug("annotate() failed open: %s", exc)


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

        target_name = name or getattr(raw_func, "__name__", type(raw_func).__name__)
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

        def _safe_create_span_and_ctx(
            args: tuple[Any, ...],
            kwargs: dict[str, Any],
        ) -> tuple[Span, Any, bool] | None:
            _drain_deferred_finalizers()
            span: Span | None = None
            try:
                tracer = trace.get_tracer(_TRACER_NAME)
                parent_ctx = context.get_current()
                ctx_attrs: dict[str, str] = {}
                if clean_conversation_id is not None:
                    parent_ctx = baggage.set_baggage(
                        "gen_ai.conversation.id", clean_conversation_id, context=parent_ctx
                    )
                    parent_ctx = baggage.set_baggage("gen_ai.session.id", clean_conversation_id, context=parent_ctx)
                    ctx_attrs["gen_ai.conversation.id"] = clean_conversation_id
                if clean_user_id is not None:
                    parent_ctx = baggage.set_baggage("user.id", clean_user_id, context=parent_ctx)
                    ctx_attrs["user.id"] = clean_user_id
                if ctx_attrs:
                    parent_ctx = _merge_context_attributes(parent_ctx, ctx_attrs)
                span = tracer.start_span(default_span_name, context=parent_ctx)
                ctx_with_span = trace.set_span_in_context(span, parent_ctx)
                recording = span.is_recording()
                if not recording:
                    return span, ctx_with_span, False

                capture = get_should_capture_content()
                needs_args = capture or (operation in {"chat", "embeddings"} and not model) or bool(tool_call_id_params)
                bound_args = _extract_args(args, kwargs) if needs_args else {}

                tool_call_id: str | None = None
                if tool_call_id_params:
                    for p in tool_call_id_params:
                        val = bound_args.get(p)
                        if val is None or (isinstance(val, str) and val == ""):
                            continue
                        tool_call_id = _safe_str(val)
                        break
                    bound_args = {k: v for k, v in bound_args.items() if k not in tool_call_id_params}

                try:
                    span.set_attribute("gen_ai.operation.name", operation)
                    if clean_conversation_id is not None:
                        span.set_attribute("gen_ai.conversation.id", clean_conversation_id)
                    if clean_user_id is not None:
                        span.set_attribute("user.id", clean_user_id)

                    if operation == "invoke_agent":
                        span.set_attribute("gen_ai.agent.name", target_name)
                        if capture:
                            _populate_agent_input(span, bound_args, var_pos_param=var_pos_param)
                    elif operation == "invoke_workflow":
                        span.set_attribute("gen_ai.workflow.name", target_name)
                        if capture:
                            _populate_agent_input(span, bound_args, var_pos_param=var_pos_param)
                    elif operation == "execute_tool":
                        span.set_attribute("gen_ai.tool.name", target_name)
                        span.set_attribute("gen_ai.tool.type", "function")
                        if tool_call_id is not None:
                            span.set_attribute("gen_ai.tool.call.id", tool_call_id)
                        if capture:
                            span.set_attribute("gen_ai.tool.call.arguments", _safe_json(bound_args))
                    elif operation in {"chat", "embeddings"}:
                        _populate_llm_input(span, operation, bound_args, model=model, provider=provider)
                    else:
                        if capture:
                            span.set_attribute("gen_ai.input.messages", _format_parts_messages("user", bound_args))
                except Exception as exc:
                    logger.debug("Failed to populate enter attributes on %s span: %s", operation, exc)

                return span, ctx_with_span, True
            except Exception as exc:
                logger.debug("Failed to create %s span: %s", operation, exc)
                _safe_end_span(span)
                return None

        def _attach_ctx(ctx_with_span: Any) -> object | None:
            try:
                return context.attach(ctx_with_span)
            except Exception as exc:
                logger.debug("Failed to attach span context for %s: %s", operation, exc)
                return None

        def _capture_gen_chunk(
            chunk: Any,
            chunks: list[Any],
            captured_chars: int,
            max_chars: int,
        ) -> int:
            if captured_chars >= max_chars:
                return captured_chars
            try:
                if isinstance(chunk, str):
                    rem = max_chars - captured_chars
                    piece = chunk[:rem]
                    chunks.append(piece)
                    return captured_chars + len(piece)
                if len(chunks) < 256:
                    chunks.append(chunk)
                    return captured_chars + len(_safe_json(chunk))
            except Exception as exc:
                logger.debug("Failed to capture %s stream chunk: %s", operation, exc)
            return captured_chars

        def _finish_span_ok(span: Span, result: Any, *, end_time: int | None = None) -> None:
            try:
                if not span.is_recording():
                    return
                skip_output = _consume_output_annotated(span)
                if operation == "execute_tool":
                    if get_should_capture_content() and result is not None and not skip_output:
                        span.set_attribute("gen_ai.tool.call.result", _safe_json(result))
                elif operation == "chat":
                    _populate_llm_output(span, result, skip_output_messages=skip_output)
                elif operation == "embeddings":
                    _populate_embedding_output(span, result)
                else:
                    if get_should_capture_content() and result is not None and not skip_output:
                        span.set_attribute("gen_ai.output.messages", _format_parts_messages("assistant", result))
            except Exception as exc:
                logger.debug("Failed to populate exit attributes on %s span: %s", operation, exc)
            finally:
                _safe_end_span(span, end_time=end_time)
                _drain_deferred_finalizers()

        def _finalize_call_result(
            span: Span,
            start_perf: float,
            result: Any,
            recording: bool,
        ) -> Any:
            try:
                if not recording:
                    _safe_end_span(span)
                    _drain_deferred_finalizers()
                    return result
                if operation == "chat" and _is_llm_stream(result):
                    capture_stream = get_should_capture_content()
                    acc = _StreamAccumulator(
                        span,
                        start_perf,
                        capture_content=capture_stream,
                        max_chars=get_max_stream_capture_chars() if capture_stream else 0,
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
                _finish_span_ok(span, result)
            except Exception as exc:
                logger.debug("Failed to finalize %s span: %s", operation, exc)
                _safe_end_span(span)
                _drain_deferred_finalizers()
            return result

        def _finalize_gen_span(
            span: Span,
            recording: bool,
            llm_acc: _StreamAccumulator | None,
            stream_error: BaseException | None,
            capture: bool,
            chunks: list[Any],
            closed_cleanly: bool,
            *,
            end_time: int | None = None,
        ) -> None:
            if not recording:
                _safe_end_span(span, end_time=end_time)
                _drain_deferred_finalizers()
                return
            if llm_acc is not None:
                if end_time is not None and llm_acc._abandoned_end_ns is None:
                    llm_acc._abandoned_end_ns = end_time
                llm_acc.finalize(stream_error)
                _drain_deferred_finalizers()
                return
            if stream_error is not None:
                try:
                    _consume_output_annotated(span)
                except Exception:
                    pass
                _safe_record_error(span, stream_error)
                _safe_end_span(span, end_time=end_time)
                _drain_deferred_finalizers()
                return
            try:
                final_val: Any = None
                if capture:
                    final_val = "".join(chunks) if chunks and all(isinstance(c, str) for c in chunks) else chunks
                _finish_span_ok(span, final_val if closed_cleanly else chunks, end_time=end_time)
            except Exception as exc:
                logger.debug("Failed to finalize %s generator span: %s", operation, exc)
                _safe_end_span(span, end_time=end_time)
                _drain_deferred_finalizers()

        def _dispatch_gen_finalize(
            span: Span,
            recording: bool,
            llm_acc: _StreamAccumulator | None,
            stream_error: BaseException | None,
            capture: bool,
            chunks: list[Any],
            closed_cleanly: bool,
        ) -> None:
            if _is_in_gc_or_reentrant_export():
                abandoned_ns = time.time_ns()
                if llm_acc is not None and llm_acc._abandoned_end_ns is None:
                    llm_acc._abandoned_end_ns = abandoned_ns
                _enqueue_deferred_callable(
                    lambda: _finalize_gen_span(
                        span,
                        recording,
                        llm_acc,
                        stream_error,
                        capture,
                        chunks,
                        closed_cleanly,
                        end_time=abandoned_ns,
                    )
                )
                return
            _finalize_gen_span(span, recording, llm_acc, stream_error, capture, chunks, closed_cleanly)

        wrapped: Any
        if is_async_gen:

            @functools.wraps(raw_func)
            async def async_gen_wrapper(*args: P.args, **kwargs: P.kwargs) -> AsyncIterator[Any]:
                start_perf = time.perf_counter()
                entered = _safe_create_span_and_ctx(args, kwargs)
                if entered is None:
                    raw_it = raw_func(*args, **kwargs)
                    sent: Any = None
                    pending_throw: BaseException | None = None
                    try:
                        while True:
                            try:
                                if pending_throw is not None:
                                    exc_to_throw = pending_throw
                                    pending_throw = None
                                    chunk = await raw_it.athrow(exc_to_throw)
                                else:
                                    chunk = await raw_it.asend(sent)
                            except StopAsyncIteration:
                                break
                            try:
                                sent = yield chunk
                            except GeneratorExit:
                                raise
                            except BaseException as caller_exc:
                                pending_throw = caller_exc
                    except BaseException:
                        aclose_fn = _extract_attr(raw_it, "aclose")
                        if callable(aclose_fn):
                            await aclose_fn()
                        raise
                    return

                span, ctx_with_span, recording = entered
                try:
                    capture = recording and get_should_capture_content()
                    max_chars = get_max_stream_capture_chars() if capture else 0
                except Exception:
                    capture = False
                    max_chars = 0
                llm_acc: _StreamAccumulator | None = None
                if recording and operation == "chat":
                    try:
                        llm_acc = _StreamAccumulator(
                            span,
                            start_perf,
                            capture_content=capture,
                            max_chars=max_chars,
                        )
                    except Exception as exc:
                        logger.debug("Failed to create stream accumulator for %s: %s", operation, exc)
                chunks: list[Any] = []
                captured_chars = 0
                it: Any = None
                closed_cleanly = False
                stream_error: BaseException | None = None
                try:
                    ctx_tok = _attach_ctx(ctx_with_span)
                    try:
                        it = raw_func(*args, **kwargs)
                    finally:
                        _safe_detach(ctx_tok)

                    sent = None
                    pending_throw = None
                    while True:
                        ctx_tok = _attach_ctx(ctx_with_span)
                        try:
                            if pending_throw is not None:
                                exc_to_throw = pending_throw
                                pending_throw = None
                                chunk = await it.athrow(exc_to_throw)
                            else:
                                chunk = await it.asend(sent)
                        except StopAsyncIteration:
                            closed_cleanly = True
                            break
                        finally:
                            _safe_detach(ctx_tok)

                        if llm_acc is not None:
                            try:
                                llm_acc.on_chunk(chunk)
                            except Exception as exc:
                                logger.debug("Failed to process %s async stream chunk: %s", operation, exc)
                        elif capture:
                            captured_chars = _capture_gen_chunk(chunk, chunks, captured_chars, max_chars)

                        try:
                            sent = yield chunk
                        except GeneratorExit:
                            raise
                        except BaseException as caller_exc:
                            pending_throw = caller_exc
                except GeneratorExit:
                    closed_cleanly = True
                    if it is not None:
                        ctx_tok = _attach_ctx(ctx_with_span)
                        try:
                            aclose_fn = _extract_attr(it, "aclose")
                            if callable(aclose_fn):
                                await aclose_fn()
                        except BaseException as exc:
                            stream_error = exc
                            raise
                        finally:
                            _safe_detach(ctx_tok)
                    raise
                except BaseException as exc:
                    stream_error = exc
                    if it is not None:
                        ctx_tok = _attach_ctx(ctx_with_span)
                        try:
                            aclose_fn = _extract_attr(it, "aclose")
                            if callable(aclose_fn):
                                await aclose_fn()
                        except BaseException as close_exc:
                            logger.debug("Failed to close inner async generator on error: %s", close_exc)
                        finally:
                            _safe_detach(ctx_tok)
                    raise
                finally:
                    _dispatch_gen_finalize(span, recording, llm_acc, stream_error, capture, chunks, closed_cleanly)

            wrapped = async_gen_wrapper

        elif is_sync_gen:

            @functools.wraps(raw_func)
            def sync_gen_wrapper(*args: P.args, **kwargs: P.kwargs) -> Iterator[Any]:
                start_perf = time.perf_counter()
                entered = _safe_create_span_and_ctx(args, kwargs)
                if entered is None:
                    return (yield from raw_func(*args, **kwargs))
                span, ctx_with_span, recording = entered
                try:
                    capture = recording and get_should_capture_content()
                    max_chars = get_max_stream_capture_chars() if capture else 0
                except Exception:
                    capture = False
                    max_chars = 0
                llm_acc: _StreamAccumulator | None = None
                if recording and operation == "chat":
                    try:
                        llm_acc = _StreamAccumulator(
                            span,
                            start_perf,
                            capture_content=capture,
                            max_chars=max_chars,
                        )
                    except Exception as exc:
                        logger.debug("Failed to create stream accumulator for %s: %s", operation, exc)
                chunks: list[Any] = []
                captured_chars = 0
                it: Any = None
                closed_cleanly = False
                stream_error: BaseException | None = None
                return_val: Any = None
                try:
                    ctx_tok = _attach_ctx(ctx_with_span)
                    try:
                        it = raw_func(*args, **kwargs)
                    finally:
                        _safe_detach(ctx_tok)

                    sent: Any = None
                    pending_throw: BaseException | None = None
                    while True:
                        ctx_tok = _attach_ctx(ctx_with_span)
                        try:
                            if pending_throw is not None:
                                exc_to_throw = pending_throw
                                pending_throw = None
                                chunk = it.throw(exc_to_throw)
                            else:
                                chunk = it.send(sent)
                        except StopIteration as stop_exc:
                            closed_cleanly = True
                            return_val = stop_exc.value
                            break
                        finally:
                            _safe_detach(ctx_tok)

                        if llm_acc is not None:
                            try:
                                llm_acc.on_chunk(chunk)
                            except Exception as exc:
                                logger.debug("Failed to process %s stream chunk: %s", operation, exc)
                        elif capture:
                            captured_chars = _capture_gen_chunk(chunk, chunks, captured_chars, max_chars)

                        try:
                            sent = yield chunk
                        except GeneratorExit:
                            raise
                        except BaseException as caller_exc:
                            pending_throw = caller_exc
                except GeneratorExit:
                    closed_cleanly = True
                    if it is not None:
                        ctx_tok = _attach_ctx(ctx_with_span)
                        try:
                            close_fn = _extract_attr(it, "close")
                            if callable(close_fn):
                                close_fn()
                        except BaseException as exc:
                            stream_error = exc
                            raise
                        finally:
                            _safe_detach(ctx_tok)
                    raise
                except BaseException as exc:
                    stream_error = exc
                    if it is not None:
                        ctx_tok = _attach_ctx(ctx_with_span)
                        try:
                            close_fn = _extract_attr(it, "close")
                            if callable(close_fn):
                                close_fn()
                        except BaseException as close_exc:
                            logger.debug("Failed to close inner generator on error: %s", close_exc)
                        finally:
                            _safe_detach(ctx_tok)
                    raise
                finally:
                    _dispatch_gen_finalize(span, recording, llm_acc, stream_error, capture, chunks, closed_cleanly)
                return return_val

            wrapped = sync_gen_wrapper

        elif is_coro_fn:

            @functools.wraps(raw_func)
            async def async_wrapper(*args: P.args, **kwargs: P.kwargs) -> Any:
                start_perf = time.perf_counter()
                entered = _safe_create_span_and_ctx(args, kwargs)
                if entered is None:
                    return await raw_func(*args, **kwargs)
                span, ctx_with_span, recording = entered
                ctx_tok = _attach_ctx(ctx_with_span)
                try:
                    result = await raw_func(*args, **kwargs)
                except BaseException as exc:
                    try:
                        _consume_output_annotated(span)
                    except Exception:
                        pass
                    _safe_record_error(span, exc)
                    _safe_end_span(span)
                    _drain_deferred_finalizers()
                    raise
                finally:
                    _safe_detach(ctx_tok)
                return _finalize_call_result(span, start_perf, result, recording)

            wrapped = async_wrapper

        else:

            @functools.wraps(raw_func)
            def sync_wrapper(*args: P.args, **kwargs: P.kwargs) -> Any:
                start_perf = time.perf_counter()
                entered = _safe_create_span_and_ctx(args, kwargs)
                if entered is None:
                    return raw_func(*args, **kwargs)
                span, ctx_with_span, recording = entered
                ctx_tok = _attach_ctx(ctx_with_span)
                try:
                    result = raw_func(*args, **kwargs)
                except BaseException as exc:
                    try:
                        _consume_output_annotated(span)
                    except Exception:
                        pass
                    _safe_record_error(span, exc)
                    _safe_end_span(span)
                    _drain_deferred_finalizers()
                    raise
                finally:
                    _safe_detach(ctx_tok)

                if inspect.iscoroutine(result):
                    coro_done = False

                    async def _await_returned_coro() -> Any:
                        nonlocal coro_done
                        inner_tok = _attach_ctx(ctx_with_span)
                        try:
                            awaited = await result
                        except BaseException as exc:
                            coro_done = True
                            try:
                                _consume_output_annotated(span)
                            except Exception:
                                pass
                            _safe_record_error(span, exc)
                            _safe_end_span(span)
                            _drain_deferred_finalizers()
                            raise
                        finally:
                            _safe_detach(inner_tok)
                        coro_done = True
                        return _finalize_call_result(span, start_perf, awaited, recording)

                    wrapped_coro = _await_returned_coro()

                    def _finalize_unawaited() -> None:
                        if coro_done:
                            return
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

                return _finalize_call_result(span, start_perf, result, recording)

            wrapped = sync_wrapper

        if is_classmethod:
            return classmethod(wrapped)  # type: ignore[return-value]
        if is_staticmethod:
            return staticmethod(wrapped)
        return wrapped

    return decorator
