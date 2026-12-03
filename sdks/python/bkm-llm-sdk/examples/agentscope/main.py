# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""AgentScope 多轮天气查询 Agent 示例（验证多轮上下文、工具调用与上报）。"""

from __future__ import annotations

import asyncio
import json
import os
import random

import bkm_llm_sdk

bkm_llm_sdk.init(
    service_name=os.getenv("OTEL_SERVICE_NAME", "bkmonitor-llm-sdk-agentscope"),
)

from agentscope.agent import Agent
from agentscope.credential import OpenAICredential
from agentscope.formatter import OpenAIChatFormatter
from agentscope.message import Msg, TextBlock
from agentscope.model import OpenAIChatModel
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import FunctionTool, Toolkit, ToolResponse

_BASE_SYSTEM_PROMPT = "你是专业气象与出行顾问，必须先调用 get_weather 工具获取城市实时天气后再回答用户问题。"
_CACHE_TEST_SUFFIX = "\n" + "请结合城市气候特征、湿度、风力与体感温度给出严谨、分点且简明的出行与穿衣建议。" * 60
SYSTEM_PROMPT = _BASE_SYSTEM_PROMPT + (_CACHE_TEST_SUFFIX if os.getenv("EXERCISE_PROMPT_CACHE") == "1" else "")


def get_weather(city: str) -> ToolResponse:
    """查询指定城市的实时天气、温度与出行建议（Mock 随机数据）。

    Args:
        city: 城市名称，例如广州、深圳。
    """
    weather_pool = [
        ("晴", (18, 28), "天气晴朗，适合户外活动。"),
        ("多云", (15, 24), "微风凉爽，注意早晚添衣。"),
        ("小雨", (12, 20), "出门请携带雨具，路面湿滑注意安全。"),
        ("雷阵雨", (20, 29), "尽量减少户外停留，注意防雷防风。"),
    ]
    condition, (low, high), advice = random.choice(weather_pool)
    payload = json.dumps(
        {
            "city": city,
            "condition": condition,
            "temperature_c": random.randint(low, high),
            "advice": advice,
        },
        ensure_ascii=False,
    )
    return ToolResponse(content=[TextBlock(text=payload)])


async def run_agent() -> None:
    conv_id = os.getenv("AGENT_SESSION_ID", "conv-cache-agentscope-1")
    turns = [
        "帮我查一下广州今天的天气，并给出穿衣建议。",
        "再帮我查一次广州今天的天气，对比刚才结果有没有变化。",
        "最后再查一次广州天气，把今天的出行要点总结成 2 条。",
    ]

    model = OpenAIChatModel(
        credential=OpenAICredential(
            api_key=os.environ["OPENAI_API_KEY"],
            base_url=os.getenv("OPENAI_BASE_URL") or None,
        ),
        model=os.getenv("LLM_MODEL", "deepseek-flash"),
        stream=False,
        formatter=OpenAIChatFormatter(),
    )

    toolkit = Toolkit()
    await toolkit.add_tool(
        FunctionTool(
            func=get_weather,
            name="get_weather",
            description="查询指定城市的实时天气、温度与出行建议（Mock 随机数据）。",
            permission=PermissionDecision(behavior=PermissionBehavior.ALLOW, message="allow"),
        )
    )

    agent = Agent(
        name="WeatherAdvisor",
        system_prompt=SYSTEM_PROMPT,
        model=model,
        toolkit=toolkit,
    )

    async with bkm_llm_sdk.trace_context(session_id=conv_id):
        for idx, prompt in enumerate(turns, 1):
            reply = await agent.reply(Msg(name="user", content=[TextBlock(text=prompt)], role="user"))
            text = reply.get_text_content() if hasattr(reply, "get_text_content") else str(reply.content)
            print(f"[Turn {idx}] Q: {prompt}\n[Turn {idx}] A: {str(text)[:120]}...")


def main() -> None:
    asyncio.run(run_agent())


if __name__ == "__main__":
    try:
        main()
    finally:
        bkm_llm_sdk.shutdown()
