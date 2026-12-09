# -*- coding: utf-8 -*-
# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""LangChain agent using bkm-llm-sdk decorator-based manual instrumentation."""

from __future__ import annotations

import json
from typing import Any

import bkm_llm_sdk
from bkm_llm_sdk import agent as bkm_agent
from bkm_llm_sdk import annotate
from bkm_llm_sdk import llm as bkm_llm
from bkm_llm_sdk import task as bkm_task
from bkm_llm_sdk import tool as bkm_tool
from config import Config
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_openai import ChatOpenAI
from weather import SYSTEM_PROMPT, WEATHER_TOOL_SCHEMA, fetch_weather


@bkm_tool
def get_weather(city: str, tool_call_id: str | None = None) -> dict[str, Any]:
    """查询指定城市的实时天气；声明 tool_call_id 形参时，SDK 自动写入 gen_ai.tool.call.id。"""
    return fetch_weather(city)


@bkm_task
def format_answer(text: str) -> str:
    """后处理步骤，演示通过 annotate() 补充自定义业务标签。"""
    cleaned = text.strip()
    annotate(tags={"instrumentation.mode": "decorator", "stage": "postprocess"})
    return cleaned


def _to_langchain_messages(messages: list[dict[str, Any]]) -> list[BaseMessage]:
    """Convert OpenAI-style dict messages to LangChain BaseMessage instances."""
    converted: list[BaseMessage] = []
    for msg in messages:
        role = str(msg.get("role") or "user").lower()
        content = str(msg.get("content") or "")
        if role == "system":
            converted.append(SystemMessage(content=content))
        elif role == "assistant":
            raw_calls = msg.get("tool_calls") or []
            lc_calls: list[dict[str, Any]] = []
            for tc in raw_calls:
                fn = tc.get("function") or {}
                raw_args = fn.get("arguments") or "{}"
                parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                lc_calls.append(
                    {
                        "id": str(tc.get("id") or ""),
                        "name": str(fn.get("name") or ""),
                        "args": parsed_args,
                    }
                )
            converted.append(AIMessage(content=content, tool_calls=lc_calls))
        elif role == "tool":
            converted.append(
                ToolMessage(
                    content=content,
                    tool_call_id=str(msg.get("tool_call_id") or ""),
                )
            )
        else:
            converted.append(HumanMessage(content=content))
    return converted


def _extract_usage(reply: Any) -> dict[str, Any] | None:
    """Extract OpenAI-compatible token usage from a LangChain AIMessage."""
    response_meta = getattr(reply, "response_metadata", None) or {}
    if isinstance(response_meta, dict):
        token_usage = response_meta.get("token_usage") or response_meta.get("usage")
        if isinstance(token_usage, dict) and token_usage:
            return dict(token_usage)

    usage_meta = getattr(reply, "usage_metadata", None)
    if not isinstance(usage_meta, dict) or not usage_meta:
        return None

    usage: dict[str, Any] = {}
    if "input_tokens" in usage_meta:
        usage["prompt_tokens"] = usage_meta["input_tokens"]
    if "output_tokens" in usage_meta:
        usage["completion_tokens"] = usage_meta["output_tokens"]
    in_details = usage_meta.get("input_token_details")
    if isinstance(in_details, dict):
        prompt_details: dict[str, Any] = {}
        if in_details.get("cache_read") is not None:
            prompt_details["cached_tokens"] = in_details["cache_read"]
        if in_details.get("cache_creation") is not None:
            prompt_details["cache_creation_tokens"] = in_details["cache_creation"]
        if prompt_details:
            usage["prompt_tokens_details"] = prompt_details
    return usage or None


def _reply_to_openai_dict(reply: Any, fallback_model: str) -> dict[str, Any]:
    """Normalize a LangChain AIMessage into an OpenAI-compatible response dict for @llm."""
    response_meta = getattr(reply, "response_metadata", None) or {}
    response_model = (
        response_meta.get("model_name") or response_meta.get("model") or fallback_model
        if isinstance(response_meta, dict)
        else fallback_model
    )
    finish_reason = response_meta.get("finish_reason") if isinstance(response_meta, dict) else None

    tool_calls: list[dict[str, Any]] = []
    for tc in getattr(reply, "tool_calls", None) or []:
        tool_calls.append(
            {
                "id": str(tc.get("id") or ""),
                "type": "function",
                "function": {
                    "name": str(tc.get("name") or ""),
                    "arguments": json.dumps(tc.get("args") or {}, ensure_ascii=False),
                },
            }
        )

    assistant_message: dict[str, Any] = {
        "role": "assistant",
        "content": getattr(reply, "content", "") or "",
    }
    if tool_calls:
        assistant_message["tool_calls"] = tool_calls

    choice: dict[str, Any] = {"message": assistant_message}
    if finish_reason:
        choice["finish_reason"] = finish_reason

    response_id = response_meta.get("id") if isinstance(response_meta, dict) else None
    result: dict[str, Any] = {
        "id": response_id or getattr(reply, "id", None),
        "model": response_model,
        "choices": [choice],
    }
    usage = _extract_usage(reply)
    if usage is not None:
        result["usage"] = usage
    return result


class DecoratorLangChainAgent:
    """装饰器接入模式：关闭 langchain 自动插桩，使用 @agent / @llm / @tool / @task / annotate 手动埋点。"""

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
            ).bind_tools([WEATHER_TOOL_SCHEMA])

    @bkm_llm(provider="openai")
    def call_model(self, *, model: str, messages: list[dict[str, Any]]) -> dict[str, Any]:
        """调用 LangChain ChatOpenAI 并返回 OpenAI 兼容响应结构，供 @llm 自动提取消息与 Token。"""
        lc_messages = _to_langchain_messages(messages)
        reply = self.llm.invoke(lc_messages)
        return _reply_to_openai_dict(reply, fallback_model=model)

    @bkm_agent(name="weather_langchain_agent")
    def run_turn(self, prompt: str) -> str:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ]

        resp = self.call_model(model=self.cfg.llm_model, messages=messages)
        choices = resp.get("choices") or []
        assistant_msg: dict[str, Any] = dict(choices[0]["message"]) if choices else {}
        messages.append(assistant_msg)

        tool_calls = assistant_msg.get("tool_calls") or []
        if tool_calls:
            for tc in tool_calls:
                fn = tc.get("function") or {}
                args = json.loads(fn.get("arguments") or "{}")
                tc_id = str(tc.get("id") or "")
                result = get_weather(city=str(args.get("city") or "深圳"), tool_call_id=tc_id)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "content": json.dumps(result, ensure_ascii=False),
                    }
                )
            resp = self.call_model(model=self.cfg.llm_model, messages=messages)
            choices = resp.get("choices") or []
            assistant_msg = dict(choices[0]["message"]) if choices else {}

        return format_answer(str(assistant_msg.get("content") or ""))

    def run(self, prompt: str, *, session_id: str, user_id: str) -> str:
        with bkm_llm_sdk.trace_context(
            session_id=session_id,
            user_id=user_id,
            attributes={"demo.instrumentation_mode": "decorator"},
        ):
            return self.run_turn(prompt)
