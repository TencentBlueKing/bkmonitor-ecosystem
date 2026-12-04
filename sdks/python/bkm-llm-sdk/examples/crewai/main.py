# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""CrewAI 多轮天气查询 Agent 示例（验证多轮上下文、工具调用与上报）。"""

from __future__ import annotations

import json
import os
import random

import bkm_llm_sdk

bkm_llm_sdk.init(
    service_name=os.getenv("OTEL_SERVICE_NAME", "bkmonitor-llm-sdk-crewai"),
)

from crewai import LLM, Agent, Crew, Task
from crewai.tools import tool

_BASE_SYSTEM_PROMPT = "你是专业气象与出行顾问，必须先调用 get_weather 工具获取城市实时天气后再回答用户问题。"
_CACHE_TEST_SUFFIX = "\n" + "请结合城市气候特征、湿度、风力与体感温度给出严谨、分点且简明的出行与穿衣建议。" * 60
SYSTEM_PROMPT = _BASE_SYSTEM_PROMPT + (_CACHE_TEST_SUFFIX if os.getenv("EXERCISE_PROMPT_CACHE") == "1" else "")


@tool("get_weather")
def get_weather(city: str) -> str:
    """查询指定城市的实时天气、温度与出行建议（Mock 随机数据）。"""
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


def main() -> None:
    conv_id = os.getenv("AGENT_SESSION_ID", "conv-cache-crewai-1")
    turns = [
        "帮我查一下杭州今天的天气，并给出穿衣建议。",
        "再帮我查一次杭州今天的天气，对比刚才结果有没有变化。",
        "最后再查一次杭州天气，把今天的出行要点总结成 2 条。",
    ]

    model_name = os.getenv("LLM_MODEL", "deepseek-flash")
    base_url = os.getenv("OPENAI_BASE_URL") or None

    history: list[str] = []
    with bkm_llm_sdk.trace_context(session_id=conv_id):
        for idx, prompt in enumerate(turns, 1):
            llm = LLM(
                model=f"openai/{model_name}",
                api_key=os.environ["OPENAI_API_KEY"],
                base_url=base_url,
                temperature=0.0,
                is_litellm=True,
            )
            agent = Agent(
                role="气象与出行顾问",
                goal="查询城市实时天气并给出严谨简明的出行与穿衣建议",
                backstory=SYSTEM_PROMPT,
                tools=[get_weather],
                llm=llm,
                verbose=False,
            )
            context_block = ("\n".join(history) + "\n") if history else ""
            task = Task(
                description=f"{context_block}当前用户问题：{prompt}",
                expected_output="简明扼要的天气查询结果与出行/穿衣建议",
                agent=agent,
            )
            crew = Crew(agents=[agent], tasks=[task], verbose=False)
            result = str(crew.kickoff())
            history.append(f"用户：{prompt}\n助手：{result}")
            print(f"[Turn {idx}] Q: {prompt}\n[Turn {idx}] A: {result[:120]}...")


if __name__ == "__main__":
    try:
        main()
    finally:
        bkm_llm_sdk.shutdown()
