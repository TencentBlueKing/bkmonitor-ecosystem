# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""Google ADK 多轮天气查询 Agent 示例（验证多轮上下文与 Prompt Cache 命中率）。"""

from __future__ import annotations

import asyncio
import os
import random

import bkm_llm_sdk

bkm_llm_sdk.init(
    service_name=os.getenv("OTEL_SERVICE_NAME", "bkmonitor-llm-sdk-google-adk"),
)

from google.adk.agents import LlmAgent
from google.adk.models.lite_llm import LiteLlm
from google.adk.runners import Runner
from google.adk.sessions.in_memory_session_service import InMemorySessionService
from google.adk.tools import FunctionTool
from google.genai import types

APP_NAME = "bkmonitor-llm-sdk-google-adk"

_BASE_SYSTEM_PROMPT = "你是专业气象与出行顾问，必须先调用 get_weather 工具获取城市实时天气后再回答用户问题。"
_CACHE_TEST_SUFFIX = "\n" + "请结合城市气候特征、湿度、风力与体感温度给出严谨、分点且简明的出行与穿衣建议。" * 60
SYSTEM_PROMPT = _BASE_SYSTEM_PROMPT + (_CACHE_TEST_SUFFIX if os.getenv("EXERCISE_PROMPT_CACHE") == "1" else "")


def get_weather(city: str) -> dict[str, object]:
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


class _NormalizedUsageLiteLlm(LiteLlm):
    """Avoid double-counting OpenAI reasoning_tokens in ADK's candidates + thoughts sum."""

    async def generate_content_async(self, llm_request, stream: bool = False):
        async for response in super().generate_content_async(llm_request, stream=stream):
            usage = getattr(response, "usage_metadata", None)
            if usage is not None:
                thoughts = usage.thoughts_token_count or 0
                candidates = usage.candidates_token_count
                prompt = usage.prompt_token_count or 0
                total = usage.total_token_count
                if (
                    thoughts > 0
                    and candidates is not None
                    and candidates >= thoughts
                    and (total is None or prompt + candidates == total)
                ):
                    usage.candidates_token_count = candidates - thoughts
            yield response


def _build_model() -> LiteLlm:
    if os.getenv("DASHSCOPE_API_KEY") and not os.getenv("OPENAI_API_KEY"):
        model_name = os.getenv("LLM_MODEL", "dashscope/qwen-plus")
        api_key = os.environ["DASHSCOPE_API_KEY"]
        base_url = os.getenv("OPENAI_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1")
    else:
        raw_model = os.getenv("LLM_MODEL", "deepseek-flash")
        api_key = os.environ["OPENAI_API_KEY"]
        base_url = os.getenv("OPENAI_BASE_URL") or None
        model_name = f"openai/{raw_model}" if base_url and "/" not in raw_model else raw_model

    kwargs: dict[str, object] = {"model": model_name, "api_key": api_key, "temperature": 0.0}
    if base_url:
        kwargs["base_url"] = base_url
    return _NormalizedUsageLiteLlm(**kwargs)


def _extract_text(content: object) -> str:
    if not content:
        return ""
    if isinstance(content, str):
        return content
    parts = getattr(content, "parts", None)
    if parts:
        return "".join(part.text for part in parts if getattr(part, "text", None))
    return getattr(content, "text", "") or ""


async def run_multi_turn(turns: list[str], user_id: str, session_id: str) -> None:
    agent = LlmAgent(
        name="weather_assistant",
        description="使用 get_weather 工具查询城市天气并给出建议",
        instruction=SYSTEM_PROMPT,
        model=_build_model(),
        tools=[FunctionTool(func=get_weather)],
    )
    session_service = InMemorySessionService()
    await session_service.create_session(app_name=APP_NAME, user_id=user_id, session_id=session_id)
    runner = Runner(app_name=APP_NAME, agent=agent, session_service=session_service)

    async with bkm_llm_sdk.trace_context(session_id=session_id, user_id=user_id):
        for idx, prompt in enumerate(turns, 1):
            user_message = types.Content(role="user", parts=[types.Part(text=prompt)])
            answer = ""
            async for event in runner.run_async(user_id=user_id, session_id=session_id, new_message=user_message):
                text = _extract_text(getattr(event, "content", None))
                if text:
                    answer = text
            print(f"[Turn {idx}] Q: {prompt}\n[Turn {idx}] A: {answer[:120]}...")


def main() -> None:
    turns = [
        "帮我查一下成都今天的天气，并给出出行建议。",
        "再帮我查一次成都今天的天气，对比刚才结果有没有变化。",
        "最后再查一次成都天气，把出行要点总结成 2 条。",
    ]
    user_id = os.getenv("AGENT_USER_ID", "demo-user")
    session_id = os.getenv("AGENT_SESSION_ID", "conv-cache-google-adk-1")
    asyncio.run(run_multi_turn(turns, user_id, session_id))


if __name__ == "__main__":
    try:
        main()
    finally:
        bkm_llm_sdk.shutdown()
