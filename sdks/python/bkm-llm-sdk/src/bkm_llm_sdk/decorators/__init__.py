# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""Python decorators and manual annotation helpers for custom/hand-rolled Agents."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, ParamSpec, TypeVar, overload

from ._core import _make_decorator, annotate
from ._state import (
    IdentityValue,
    _max_stream_capture_chars,  # noqa: F401
    _reset_runtime_config,  # noqa: F401
    _set_runtime_config,  # noqa: F401
    _should_capture_content,  # noqa: F401
)

P = ParamSpec("P")
ReturnT = TypeVar("ReturnT")


@overload
def agent(func: Callable[P, ReturnT]) -> Callable[P, ReturnT]: ...


@overload
def agent(
    *,
    name: str | None = None,
    session_id: IdentityValue = None,
    user_id: IdentityValue = None,
) -> Callable[[Callable[P, ReturnT]], Callable[P, ReturnT]]: ...


def agent(
    func: Callable[P, ReturnT] | None = None,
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
def tool(func: Callable[P, ReturnT]) -> Callable[P, ReturnT]: ...


@overload
def tool(*, name: str | None = None) -> Callable[[Callable[P, ReturnT]], Callable[P, ReturnT]]: ...


def tool(func: Callable[P, ReturnT] | None = None, *, name: str | None = None) -> Any:
    """Decorate a tool function (`execute_tool` span)."""
    dec = _make_decorator("execute_tool", name=name)
    return dec(func) if func is not None else dec


@overload
def llm(func: Callable[P, ReturnT]) -> Callable[P, ReturnT]: ...


@overload
def llm(
    *,
    name: str | None = None,
    model: str | None = None,
    provider: str | None = None,
) -> Callable[[Callable[P, ReturnT]], Callable[P, ReturnT]]: ...


def llm(
    func: Callable[P, ReturnT] | None = None,
    *,
    name: str | None = None,
    model: str | None = None,
    provider: str | None = None,
) -> Any:
    """Decorate an LLM call (`chat` span with OpenAI-compatible usage/message extraction; use `annotate()` for custom HTTP formats)."""
    dec = _make_decorator("chat", name=name, model=model, provider=provider)
    return dec(func) if func is not None else dec


@overload
def embedding(func: Callable[P, ReturnT]) -> Callable[P, ReturnT]: ...


@overload
def embedding(
    *,
    name: str | None = None,
    model: str | None = None,
    provider: str | None = None,
) -> Callable[[Callable[P, ReturnT]], Callable[P, ReturnT]]: ...


def embedding(
    func: Callable[P, ReturnT] | None = None,
    *,
    name: str | None = None,
    model: str | None = None,
    provider: str | None = None,
) -> Any:
    """Decorate an embedding call (`embeddings` span)."""
    dec = _make_decorator("embeddings", name=name, model=model, provider=provider)
    return dec(func) if func is not None else dec


@overload
def chain(func: Callable[P, ReturnT]) -> Callable[P, ReturnT]: ...


@overload
def chain(*, name: str | None = None) -> Callable[[Callable[P, ReturnT]], Callable[P, ReturnT]]: ...


def chain(func: Callable[P, ReturnT] | None = None, *, name: str | None = None) -> Any:
    """Decorate a workflow/chain function (`invoke_workflow` span)."""
    dec = _make_decorator("invoke_workflow", name=name)
    return dec(func) if func is not None else dec


@overload
def task(func: Callable[P, ReturnT]) -> Callable[P, ReturnT]: ...


@overload
def task(*, name: str | None = None) -> Callable[[Callable[P, ReturnT]], Callable[P, ReturnT]]: ...


def task(func: Callable[P, ReturnT] | None = None, *, name: str | None = None) -> Any:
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
