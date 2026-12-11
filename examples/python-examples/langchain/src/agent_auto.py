# -*- coding: utf-8 -*-
# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""LangChain agent using bkm-llm-sdk automatic instrumentation."""

from __future__ import annotations

from typing import Any

import bkm_llm_sdk
from config import Config
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from langchain_core.tools import tool as lc_tool
from langchain_openai import ChatOpenAI
from opentelemetry import trace
from weather import SYSTEM_PROMPT, fetch_weather

_TRACER = trace.get_tracer(__name__)


@lc_tool
def get_weather(city: str) -> dict[str, Any]:
    """查询指定城市的实时天气、温度与出行建议。"""
    return fetch_weather(city)


class AutoLangChainAgent:
    """自动接入模式：依赖 bkm_llm_sdk.init() 自动激活 LangChain 插桩，无需手写埋点装饰器。"""

    def __init__(self, cfg: Config, chat_model: Any | None = None) -> None:
        self.cfg = cfg
        if chat_model is not None:
            self.llm = chat_model
        else:
            if not cfg.openai_api_key:
                raise ValueError("OPENAI_API_KEY is required")
            self.llm = ChatOpenAI(
                model=cfg.llm_model,
                api_key=cfg.openai_api_key,
                base_url=cfg.openai_base_url,
                temperature=0.0,
            ).bind_tools([get_weather])

    def run(self, prompt: str, *, session_id: str, user_id: str) -> str:
        messages: list[BaseMessage] = [
            SystemMessage(content=SYSTEM_PROMPT),
            HumanMessage(content=prompt),
        ]
        # 通过 trace_context 透传会话 ID、用户 ID 与自定义业务维度，并用父 Span 串联单次对话内的模型与工具调用
        with bkm_llm_sdk.trace_context(
            session_id=session_id,
            user_id=user_id,
            attributes={"demo.instrumentation_mode": "auto"},
        ):
            with _TRACER.start_as_current_span("chat_turn"):
                reply = self.llm.invoke(messages)
                messages.append(reply)

                tool_calls = getattr(reply, "tool_calls", None) or []
                if tool_calls:
                    for tc in tool_calls:
                        # 直接传入 ToolCall 字典，LangChain 会返回 ToolMessage 并透传 tool_call_id 到自动埋点 Span
                        messages.append(get_weather.invoke(tc))
                    reply = self.llm.invoke(messages)

                return str(getattr(reply, "content", "") or "").strip()
