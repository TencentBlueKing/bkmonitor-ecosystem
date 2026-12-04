# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""LangGraph 多轮天气查询 Agent 示例（验证多轮上下文与 Prompt Cache 命中率）。"""

from __future__ import annotations

import os
import random

import bkm_llm_sdk

bkm_llm_sdk.init(
    service_name=os.getenv("OTEL_SERVICE_NAME", "bkmonitor-llm-sdk-langgraph"),
)

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

_BASE_SYSTEM_PROMPT = "你是专业气象与出行顾问，必须先调用 get_weather 工具获取城市实时天气后再回答用户问题。"
_CACHE_TEST_SUFFIX = "\n" + "请结合城市气候特征、湿度、风力与体感温度给出严谨、分点且简明的出行与穿衣建议。" * 60
SYSTEM_PROMPT = _BASE_SYSTEM_PROMPT + (_CACHE_TEST_SUFFIX if os.getenv("EXERCISE_PROMPT_CACHE") == "1" else "")


@tool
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


def build_graph():
    llm = ChatOpenAI(
        model=os.getenv("LLM_MODEL", "deepseek-flash"),
        api_key=os.environ["OPENAI_API_KEY"],
        base_url=os.getenv("OPENAI_BASE_URL") or None,
        temperature=0.0,
    ).bind_tools([get_weather])

    def call_model(state: MessagesState):
        return {"messages": [llm.invoke(state["messages"])]}

    graph = StateGraph(MessagesState)
    graph.add_node("agent", call_model)
    graph.add_node("tools", ToolNode([get_weather]))
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", tools_condition)
    graph.add_edge("tools", "agent")
    graph.add_edge("agent", END)
    return graph.compile()


def main() -> None:
    conv_id = os.getenv("AGENT_SESSION_ID", "conv-cache-langgraph-1")
    turns = [
        "帮我查一下上海今天的天气，并给出出行建议。",
        "再帮我查一次上海今天的天气，看看结果是否一致。",
        "最后再查一次上海天气，把出行要点总结成 2 条。",
    ]

    app = build_graph()
    history: list[object] = [SystemMessage(content=SYSTEM_PROMPT)]
    with bkm_llm_sdk.trace_context(session_id=conv_id):
        for idx, prompt in enumerate(turns, 1):
            history.append(HumanMessage(content=prompt))
            result = app.invoke({"messages": history})
            history = list(result["messages"])
            answer = history[-1].content
            print(f"[Turn {idx}] Q: {prompt}\n[Turn {idx}] A: {str(answer)[:120]}...")


if __name__ == "__main__":
    try:
        main()
    finally:
        bkm_llm_sdk.shutdown()
