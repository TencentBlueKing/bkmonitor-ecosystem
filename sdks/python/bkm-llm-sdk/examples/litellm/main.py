# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""LiteLLM 多轮天气查询 Agent 示例（验证多轮上下文与 Prompt Cache 命中率）。"""

from __future__ import annotations

import json
import os
import random

import bkm_llm_sdk

bkm_llm_sdk.init(
    service_name=os.getenv("OTEL_SERVICE_NAME", "bkmonitor-llm-sdk-litellm"),
)

import litellm

_BASE_SYSTEM_PROMPT = "你是专业气象与出行顾问，必须先调用 get_weather 工具获取城市实时天气后再回答用户问题。"
_CACHE_TEST_SUFFIX = "\n" + "请结合城市气候特征、湿度、风力与体感温度给出严谨、分点且简明的出行与穿衣建议。" * 60
SYSTEM_PROMPT = _BASE_SYSTEM_PROMPT + (_CACHE_TEST_SUFFIX if os.getenv("EXERCISE_PROMPT_CACHE") == "1" else "")


@bkm_llm_sdk.tool
def get_weather(city: str, tool_call_id: str | None = None) -> dict[str, object]:
    """查询指定城市的实时天气、温度与出行建议（Mock 随机数据）。"""
    weather_pool = [
        ("晴", (18, 28), "天气晴朗，适合户外活动。"),
        ("多云", (15, 24), "微风凉爽，注意早晚添衣。"),
        ("小雨", (12, 20), "出门请携带雨具，路面湿滑注意安全。"),
        ("雷阵雨", (20, 29), "尽量减少户外停留，注意防雷防风。"),
    ]
    condition, (low, high), advice = random.choice(weather_pool)
    return {
        "city": city,
        "condition": condition,
        "temperature_c": random.randint(low, high),
        "advice": advice,
    }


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


def main() -> None:
    conv_id = os.getenv("AGENT_SESSION_ID", "conv-cache-litellm-1")
    turns = [
        "帮我查一下北京今天的天气，并给出出行建议。",
        "再帮我查一次北京今天的天气，对比刚才结果有没有变化。",
        "最后再查一次北京天气，把出行建议总结成 2 条。",
    ]
    raw_model = os.getenv("LLM_MODEL", "deepseek-flash")
    api_base = os.getenv("OPENAI_BASE_URL") or None
    model = f"openai/{raw_model}" if api_base and "/" not in raw_model else raw_model

    messages: list[dict[str, object]] = [{"role": "system", "content": SYSTEM_PROMPT}]
    with bkm_llm_sdk.trace_context(session_id=conv_id):
        for idx, prompt in enumerate(turns, 1):
            messages.append({"role": "user", "content": prompt})
            resp = litellm.completion(
                model=model,
                messages=messages,
                tools=TOOLS_SCHEMA,
                api_base=api_base,
                temperature=0.0,
            )
            assistant_msg = resp.choices[0].message
            messages.append(assistant_msg.model_dump(exclude_none=True))
            for tc in getattr(assistant_msg, "tool_calls", None) or []:
                args = json.loads(tc.function.arguments or "{}")
                result = get_weather(city=str(args.get("city", "北京")), tool_call_id=tc.id)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": json.dumps(result, ensure_ascii=False),
                    }
                )
            if getattr(assistant_msg, "tool_calls", None):
                resp = litellm.completion(
                    model=model,
                    messages=messages,
                    api_base=api_base,
                    temperature=0.0,
                )
                assistant_msg = resp.choices[0].message
                messages.append(assistant_msg.model_dump(exclude_none=True))
            print(f"[Turn {idx}] Q: {prompt}\n[Turn {idx}] A: {str(assistant_msg.content)[:120]}...")


if __name__ == "__main__":
    try:
        main()
    finally:
        bkm_llm_sdk.shutdown()
