# -*- coding: utf-8 -*-
# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""Configuration for the LangChain BlueKing APM observability demo."""

from __future__ import annotations

import os
from enum import Enum


class InstrumentationMode(str, Enum):
    """Supported instrumentation modes controlled by INSTRUMENTATION_MODE."""

    AUTO = "auto"
    DECORATOR = "decorator"


class Config:
    """Runtime configuration loaded from environment variables."""

    def __init__(self) -> None:
        raw_mode = os.getenv("INSTRUMENTATION_MODE", InstrumentationMode.AUTO.value).strip().lower()
        try:
            self.instrumentation_mode = InstrumentationMode(raw_mode)
        except ValueError as exc:
            valid = ", ".join(mode.value for mode in InstrumentationMode)
            raise ValueError(f"Unsupported INSTRUMENTATION_MODE={raw_mode!r}; expected one of: {valid}") from exc

        self.token = os.getenv("TOKEN", "").strip()
        self.service_name = (
            os.getenv("SERVICE_NAME", "").strip() or os.getenv("OTEL_SERVICE_NAME", "").strip() or "langchain-demo"
        )
        self.otlp_endpoint = (
            os.getenv("OTLP_ENDPOINT", "").strip()
            or os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
            or "http://127.0.0.1:4318"
        )

        self.enable_traces = self._get_env_bool("ENABLE_TRACES", True)
        self.enable_metrics = self._get_env_bool("ENABLE_METRICS", True)
        self.enable_logs = self._get_env_bool("ENABLE_LOGS", True)
        self.capture_content = self._get_env_bool("CAPTURE_CONTENT", True)

        self.openai_api_key = os.getenv("OPENAI_API_KEY", "").strip()
        self.openai_base_url = os.getenv("OPENAI_BASE_URL", "").strip() or None
        self.llm_model = os.getenv("LLM_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini"

        self.http_address = os.getenv("HTTP_ADDRESS", "0.0.0.0").strip() or "0.0.0.0"
        self.http_port = int(os.getenv("HTTP_PORT", "8080"))
        self.auto_query = self._get_env_bool("AUTO_QUERY", True)
        self.query_interval = max(1, int(os.getenv("QUERY_INTERVAL", "15")))
        self.run_once = self._get_env_bool("RUN_ONCE", False)
        self.default_session_id = os.getenv("AGENT_SESSION_ID", "demo-langchain-session").strip()
        self.default_user_id = os.getenv("AGENT_USER_ID", "demo-user").strip()

    @staticmethod
    def _get_env_bool(key: str, default: bool) -> bool:
        value = os.getenv(key)
        if value is None:
            return default
        return value.strip().lower() in ("true", "1", "yes", "on")


config = Config()
