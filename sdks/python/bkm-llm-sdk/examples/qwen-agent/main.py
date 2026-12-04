# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""Qwen-Agent 多轮天气查询 Agent 示例（验证多轮上下文、工具调用与上报）。"""

from __future__ import annotations

import json
import os
import random

import bkm_llm_sdk

bkm_llm_sdk.init(
    service_name=os.getenv("OTEL_SERVICE_NAME", "bkmonitor-llm-sdk-qwen-agent"),
)

from qwen_agent.agents import Assistant
from qwen_agent.tools.base import BaseTool, register_tool

_BASE_SYSTEM_PROMPT = "你是专业气象与出行顾问，必须先调用 get_weather 工具获取城市实时天气后再回答用户问题。"
_CACHE_TEST_SUFFIX = "\n" + "请结合城市气候特征、湿度、风力与体感温度给出严谨、分点且简明的出行与穿衣建议。" * 60
SYSTEM_PROMPT = _BASE_SYSTEM_PROMPT + (_CACHE_TEST_SUFFIX if os.getenv("EXERCISE_PROMPT_CACHE") == "1" else "")


@register_tool("get_weather")
class GetWeatherTool(BaseTool):
    description = "查询指定城市的实时天气、温度与出行建议（Mock 随机数据）。"
    parameters = {
        "type": "object",
        "properties": {
            "city": {
                "type": "string",
                "description": "要查询的城市名称，例如南京、北京",
            }
        },
        "required": ["city"],
    }

    def call(self, params: str, **kwargs) -> str:
        args = json.loads(params) if isinstance(params, str) else params
        city = args.get("city", "南京")
        weather_pool = [
            ("晴", (18, 28), "天气晴朗，适合户外活动。"),
            ("多云", (15, 24), "微风凉爽，注意早晚添衣。"),
            ("小雨", (12, 20), "出门请携带雨具，路面湿滑注意安全。"),
            ("雷阵雨", (20, 29), "尽量减少户外停留，注意防雷防风。"),
        ]
        condition, (low, high), advice = random.choice(weather_pool)
        return json.dumps(
            {
                "city": city,
                "condition": condition,
                "temperature_c": random.randint(low, high),
                "advice": advice,
            },
            ensure_ascii=False,
        )


def _patch_oai_tool_call_id(llm: object) -> None:
    """Fix Qwen-Agent 0.0.34 sending `id` instead of OpenAI-standard `tool_call_id` on tool messages."""
    orig_convert = llm.convert_messages_to_dicts  # type: ignore[attr-defined]

    def _convert(messages):  # type: ignore[no-untyped-def]
        converted = orig_convert(messages)
        fixed = []
        for msg in converted:
            if isinstance(msg, dict) and msg.get("role") == "tool":
                call_id = msg.get("tool_call_id") or msg.get("id") or (msg.get("extra") or {}).get("function_id")
                clean = {"role": "tool", "content": msg.get("content", "")}
                if call_id:
                    clean["tool_call_id"] = str(call_id)
                if msg.get("name"):
                    clean["name"] = msg["name"]
                fixed.append(clean)
            else:
                fixed.append(msg)
        return fixed

    llm.convert_messages_to_dicts = _convert  # type: ignore[attr-defined]


def main() -> None:
    conv_id = os.getenv("AGENT_SESSION_ID", "conv-cache-qwen-agent-1")
    turns = [
        "帮我查一下南京今天的天气，并给出穿衣建议。",
        "再帮我查一次南京今天的天气，对比刚才结果有没有变化。",
        "最后再查一次南京天气，把今天的出行要点总结成 2 条。",
    ]

    llm_cfg = {
        "model": os.getenv("LLM_MODEL", "deepseek-flash"),
        "model_server": os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1"),
        "api_key": os.environ["OPENAI_API_KEY"],
        "generate_cfg": {"temperature": 0.0, "use_raw_api": True},
    }

    bot = Assistant(
        llm=llm_cfg,
        system_message=SYSTEM_PROMPT,
        function_list=["get_weather"],
    )
    _patch_oai_tool_call_id(bot.llm)

    messages: list[dict[str, object]] = []
    with bkm_llm_sdk.trace_context(session_id=conv_id):
        for idx, prompt in enumerate(turns, 1):
            messages.append({"role": "user", "content": prompt})
            last_responses: list[dict[str, object]] = []
            for responses in bot.run(messages=messages):
                last_responses = responses
            messages.extend(last_responses)
            answer = ""
            for item in reversed(last_responses):
                if item.get("role") == "assistant" and item.get("content"):
                    answer = str(item["content"])
                    break
            print(f"[Turn {idx}] Q: {prompt}\n[Turn {idx}] A: {answer[:120]}...")


if __name__ == "__main__":
    try:
        main()
    finally:
        bkm_llm_sdk.shutdown()
