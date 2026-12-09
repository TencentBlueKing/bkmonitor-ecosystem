# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""Pytest fixtures to reset OpenTelemetry global providers between tests."""

from __future__ import annotations

import pytest
from opentelemetry import metrics, trace

import bkm_llm_sdk
from bkm_llm_sdk import sdk as sdk_mod
from bkm_llm_sdk._exporters import otel_logs as _logs


@pytest.fixture(autouse=True)
def reset_otel_tracer_provider() -> None:
    yield
    bkm_llm_sdk.shutdown()
    sdk_mod._SHUTDOWN_TRACER_PROVIDER = None
    sdk_mod._SHUTDOWN_LOGGER_PROVIDER = None
    sdk_mod._SHUTDOWN_METER_PROVIDER = None
    trace._TRACER_PROVIDER = None
    trace._TRACER_PROVIDER_SET_ONCE._done = False
    metrics._internal._METER_PROVIDER = None
    metrics._internal._METER_PROVIDER_SET_ONCE._done = False
    _logs._internal._LOGGER_PROVIDER = None
    _logs._internal._LOGGER_PROVIDER_SET_ONCE._done = False
