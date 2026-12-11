# -*- coding: utf-8 -*-
# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""LangChain observability demo supporting auto and decorator instrumentation modes."""

from __future__ import annotations

import logging
import os
import signal
import threading
from typing import Any

import bkm_llm_sdk
import requests
from config import Config, InstrumentationMode, config
from flask import Flask, jsonify, request
from werkzeug.serving import BaseWSGIServer, make_server

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)
logging.getLogger("werkzeug").disabled = True

SAMPLE_PROMPTS = [
    "帮我查一下深圳今天的天气，并给出穿衣建议。",
    "帮我查一下北京今天的天气，并给出出行建议。",
    "帮我查一下上海今天的天气，适合户外运动吗？",
]


def init_telemetry(cfg: Config) -> list[str]:
    """Initialize bkm-llm-sdk before importing LangChain modules."""
    if cfg.instrumentation_mode == InstrumentationMode.DECORATOR:
        # 装饰器接入模式：禁用 langchain 自动插桩，避免与 @agent / @llm / @tool 产生重复 Span
        disabled = [
            item.strip() for item in os.getenv("OTEL_PYTHON_DISABLED_INSTRUMENTATIONS", "").split(",") if item.strip()
        ]
        if "langchain" not in {item.lower().replace("-", "_") for item in disabled}:
            disabled.append("langchain")
        os.environ["OTEL_PYTHON_DISABLED_INSTRUMENTATIONS"] = ",".join(disabled)

    return bkm_llm_sdk.init(
        # ❗❗【非常重要】应用服务唯一标识，一个应用可以有多个服务，通过该属性区分
        service_name=cfg.service_name,
        # ❗❗【非常重要】数据上报地址，请根据页面指引提供的 HTTP OTLP 接入地址进行填写
        endpoint=cfg.otlp_endpoint,
        # ❗❗【非常重要】请传入蓝鲸 APM 应用 Token，SDK 会自动写入 x-bk-token 请求头
        api_key=cfg.token or None,
        traces={
            "enabled": cfg.enable_traces,
            "exporter": {
                "capture_content": cfg.capture_content,
            },
        },
        metrics={"enabled": cfg.enable_metrics},
        logs={"enabled": cfg.enable_logs},
    )


def create_agent(cfg: Config) -> Any:
    """Import LangChain agent implementation only after bkm_llm_sdk.init() completes."""
    if cfg.instrumentation_mode == InstrumentationMode.DECORATOR:
        from agent_decorator import DecoratorLangChainAgent

        return DecoratorLangChainAgent(cfg)

    from agent_auto import AutoLangChainAgent

    return AutoLangChainAgent(cfg)


def create_app(cfg: Config, agent_runner: Any) -> Flask:
    """Create the Flask HTTP app exposing /health and /chat."""
    app = Flask(cfg.service_name)

    def health() -> Any:
        return jsonify({"status": "ok", "mode": cfg.instrumentation_mode.value})

    def chat() -> Any:
        payload = request.get_json(silent=True) or {}
        prompt = str(payload.get("prompt") or SAMPLE_PROMPTS[0]).strip()
        session_id = str(payload.get("session_id") or cfg.default_session_id).strip()
        user_id = str(payload.get("user_id") or cfg.default_user_id).strip()
        answer = agent_runner.run(prompt, session_id=session_id, user_id=user_id)
        return jsonify(
            {
                "mode": cfg.instrumentation_mode.value,
                "session_id": session_id,
                "user_id": user_id,
                "answer": answer,
            }
        )

    app.add_url_rule("/health", view_func=health, methods=["GET"])
    app.add_url_rule("/chat", view_func=chat, methods=["POST"])
    return app


def start_background_querier(cfg: Config, stop_event: threading.Event) -> threading.Thread:
    """Periodically call local /chat endpoint to continuously generate telemetry data."""
    url = f"http://127.0.0.1:{cfg.http_port}/chat"

    def _loop() -> None:
        # 等待本地 HTTP 服务就绪后立即发送首次请求，便于快速在 APM 中查看数据
        if stop_event.wait(2):
            return
        idx = 0
        while not stop_event.is_set():
            prompt = SAMPLE_PROMPTS[idx % len(SAMPLE_PROMPTS)]
            idx += 1
            try:
                resp = requests.post(
                    url,
                    json={
                        "prompt": prompt,
                        "session_id": cfg.default_session_id,
                        "user_id": cfg.default_user_id,
                    },
                    timeout=120,
                )
                resp.raise_for_status()
                data = resp.json()
                logger.info(
                    "[querier][mode=%s] Q=%s | A=%s",
                    data.get("mode"),
                    prompt,
                    str(data.get("answer", ""))[:120],
                )
            except Exception as exc:  # pylint: disable=broad-except
                logger.error("[querier] request failed: %s", exc)
            stop_event.wait(cfg.query_interval)

    thread = threading.Thread(target=_loop, name="langchain-querier", daemon=True)
    thread.start()
    return thread


def main() -> None:
    activated = init_telemetry(config)
    logger.info(
        "[telemetry] initialized: mode=%s, service=%s, endpoint=%s, activated_instrumentors=%s",
        config.instrumentation_mode.value,
        config.service_name,
        config.otlp_endpoint,
        activated,
    )

    agent_runner = create_agent(config)

    if config.run_once:
        try:
            answer = agent_runner.run(
                SAMPLE_PROMPTS[0],
                session_id=config.default_session_id,
                user_id=config.default_user_id,
            )
            logger.info("[run_once][mode=%s] A=%s", config.instrumentation_mode.value, answer)
        finally:
            bkm_llm_sdk.shutdown()
        return

    app = create_app(config, agent_runner)
    server: BaseWSGIServer = make_server(config.http_address, config.http_port, app, threaded=True)
    stop_event = threading.Event()

    def _handle_signal(_signum: int, _frame: Any) -> None:
        stop_event.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    querier_thread: threading.Thread | None = None
    if config.auto_query:
        querier_thread = start_background_querier(config, stop_event)

    logger.info(
        "[http] serving LangChain demo (%s mode) on http://%s:%s",
        config.instrumentation_mode.value,
        config.http_address,
        config.http_port,
    )
    try:
        server.serve_forever()
    finally:
        stop_event.set()
        if querier_thread is not None:
            querier_thread.join(timeout=5)
        bkm_llm_sdk.shutdown()
        logger.info("[main] shutdown complete")


if __name__ == "__main__":
    main()
