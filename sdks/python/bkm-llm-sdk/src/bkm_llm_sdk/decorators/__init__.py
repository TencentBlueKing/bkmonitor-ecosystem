"""Python decorators and manual annotation helpers for custom/hand-rolled Agents."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, ParamSpec, TypeVar, overload

from ._core import _make_decorator, annotate
from ._messages import _has_content_blocks  # noqa: F401
from ._state import (
    IdentityValue,
    _drain_deferred_finalizers,  # noqa: F401
    _max_stream_capture_chars,  # noqa: F401
    _reset_runtime_config,  # noqa: F401
    _set_runtime_config,  # noqa: F401
    _should_capture_content,  # noqa: F401
)

P = ParamSpec("P")
R = TypeVar("R")


@overload
def agent(func: Callable[P, R], /) -> Callable[P, R]: ...


@overload
def agent(
    *,
    name: str | None = None,
    session_id: IdentityValue = None,
    user_id: IdentityValue = None,
) -> Callable[[Callable[P, R]], Callable[P, R]]: ...


def agent(
    func: Callable[P, R] | None = None,
    *,
    name: str | None = None,
    session_id: IdentityValue = None,
    user_id: IdentityValue = None,
) -> Any:
    """Decorate an Agent entrypoint (root or nested `invoke_agent` span)."""
    dec = _make_decorator(
        "invoke_agent",
        name=name,
        session_id=session_id,
        user_id=user_id,
    )
    return dec(func) if func is not None else dec


@overload
def tool(func: Callable[P, R], /) -> Callable[P, R]: ...


@overload
def tool(*, name: str | None = None) -> Callable[[Callable[P, R]], Callable[P, R]]: ...


def tool(func: Callable[P, R] | None = None, *, name: str | None = None) -> Any:
    """Decorate a tool function (`execute_tool` span)."""
    dec = _make_decorator("execute_tool", name=name)
    return dec(func) if func is not None else dec


@overload
def llm(func: Callable[P, R], /) -> Callable[P, R]: ...


@overload
def llm(
    *,
    name: str | None = None,
    model: str | None = None,
    provider: str | None = None,
) -> Callable[[Callable[P, R]], Callable[P, R]]: ...


def llm(
    func: Callable[P, R] | None = None,
    *,
    name: str | None = None,
    model: str | None = None,
    provider: str | None = None,
) -> Any:
    """Decorate an LLM call (`chat` span with OpenAI/Anthropic/Gemini-compatible usage and message extraction)."""
    dec = _make_decorator("chat", name=name, model=model, provider=provider)
    return dec(func) if func is not None else dec


@overload
def embedding(func: Callable[P, R], /) -> Callable[P, R]: ...


@overload
def embedding(
    *,
    name: str | None = None,
    model: str | None = None,
    provider: str | None = None,
) -> Callable[[Callable[P, R]], Callable[P, R]]: ...


def embedding(
    func: Callable[P, R] | None = None,
    *,
    name: str | None = None,
    model: str | None = None,
    provider: str | None = None,
) -> Any:
    """Decorate an embedding call (`embeddings` span)."""
    dec = _make_decorator("embeddings", name=name, model=model, provider=provider)
    return dec(func) if func is not None else dec


@overload
def chain(func: Callable[P, R], /) -> Callable[P, R]: ...


@overload
def chain(*, name: str | None = None) -> Callable[[Callable[P, R]], Callable[P, R]]: ...


def chain(func: Callable[P, R] | None = None, *, name: str | None = None) -> Any:
    """Decorate a workflow/chain function (`invoke_workflow` span)."""
    dec = _make_decorator("invoke_workflow", name=name)
    return dec(func) if func is not None else dec


@overload
def task(func: Callable[P, R], /) -> Callable[P, R]: ...


@overload
def task(*, name: str | None = None) -> Callable[[Callable[P, R]], Callable[P, R]]: ...


def task(func: Callable[P, R] | None = None, *, name: str | None = None) -> Any:
    """Decorate a custom task step (`task` span)."""
    dec = _make_decorator("task", name=name)
    return dec(func) if func is not None else dec


__all__ = [
    "agent",
    "annotate",
    "chain",
    "embedding",
    "llm",
    "task",
    "tool",
]
