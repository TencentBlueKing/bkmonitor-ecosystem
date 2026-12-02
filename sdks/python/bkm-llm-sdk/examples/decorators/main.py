# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""其他 Agent（手动插桩）多轮天气查询示例：纯 HTTP + @agent / @llm / @tool / @task / annotate。"""

from __future__ import annotations

import json
import os
import random

import requests

import bkm_llm_sdk
from bkm_llm_sdk import agent, annotate, llm, task, tool

bkm_llm_sdk.init(
    service_name=os.getenv("OTEL_SERVICE_NAME", "bkmonitor-llm-sdk-decorators"),
)

SYSTEM_PROMPT = "你是专业气象顾问，必须先调用 get_weather 工具获取城市实时天气，再给出简明穿衣建议。"

TOOLS_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "查询指定城市的实时天气、温度与出行建议",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "城市名称，如 北京、上海、深圳"},
                },
                "required": ["city"],
            },
        },
    }
]


@tool
def get_weather(city: str, tool_call_id: str | None = None) -> dict[str, object]:
    """查询指定城市的实时天气（Mock 随机数据）；tool_call_id 自动写入 gen_ai.tool.call.id。"""
    weather_pool = [
        ("晴", (18, 28), "天气晴朗，适合户外活动。"),
        ("多云", (15, 24), "微风凉爽，注意早晚添衣。"),
        ("小雨", (12, 20), "出门请携带雨具。"),
    ]
    condition, (low, high), advice = random.choice(weather_pool)
    return {
        "city": city,
        "condition": condition,
        "temperature_c": random.randint(low, high),
        "advice": advice,
    }


@llm(provider="openai")
def call_chat_completions(
    *,
    model: str,
    messages: list[dict[str, object]],
    tools: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    """原生 HTTP 调用 OpenAI 兼容接口，返回标准 JSON 字典即可自动提取消息与 Token。"""
    base_url = (os.getenv("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
    api_key = os.getenv("OPENAI_API_KEY", "")
    payload: dict[str, object] = {
        "model": model,
        "messages": messages,
        "temperature": 0.0,
    }
    if tools:
        payload["tools"] = tools
    resp = requests.post(
        f"{base_url}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json=payload,
        timeout=60,
    )
    resp.raise_for_status()
    return dict(resp.json())


@task
def format_answer(text: str) -> str:
    """后处理步骤，演示 annotate() 补充自定义业务标签。"""
    cleaned = text.strip()
    annotate(tags={"stage": "postprocess"})
    return cleaned


@agent(name="weather_manual_agent")
def run_turn(prompt: str, messages: list[dict[str, object]], model: str) -> str:
    messages.append({"role": "user", "content": prompt})
    resp = call_chat_completions(model=model, messages=messages, tools=TOOLS_SCHEMA)
    choices = resp.get("choices") or []
    assistant_msg: dict[str, object] = dict(choices[0]["message"]) if choices else {}
    messages.append(assistant_msg)

    tool_calls = assistant_msg.get("tool_calls") or []
    if isinstance(tool_calls, list) and tool_calls:
        for tc in tool_calls:
            fn = tc.get("function") or {}
            args = json.loads(fn.get("arguments") or "{}")
            tc_id = tc.get("id")
            result = get_weather(city=str(args.get("city", "深圳")), tool_call_id=tc_id)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc_id,
                    "content": json.dumps(result, ensure_ascii=False),
                }
            )
        resp = call_chat_completions(model=model, messages=messages)
        choices = resp.get("choices") or []
        assistant_msg = dict(choices[0]["message"]) if choices else {}
        messages.append(assistant_msg)

    return format_answer(str(assistant_msg.get("content") or ""))


def main() -> None:
    session_id = os.getenv("AGENT_SESSION_ID", "sess-decorators-1")
    model = os.getenv("LLM_MODEL", "deepseek-flash")
    turns = [
        "帮我查一下深圳今天的天气，并给出穿衣建议。",
        "再帮我查一下北京今天的天气，对比两地温差。",
    ]
    messages: list[dict[str, object]] = [{"role": "system", "content": SYSTEM_PROMPT}]
    with bkm_llm_sdk.trace_context(session_id=session_id, user_id="demo-user"):
        for idx, prompt in enumerate(turns, 1):
            answer = run_turn(prompt, messages, model)
            print(f"[Turn {idx}] Q: {prompt}\n[Turn {idx}] A: {answer[:120]}...")


if __name__ == "__main__":
    try:
        main()
    finally:
        bkm_llm_sdk.shutdown()
