# -*- coding: utf-8 -*-
# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.


from . import base, open

# 条件导入inner模块
__all__ = ["base", "open", "get_context"]

try:
    from . import inner

    __all__.append("inner")
except ImportError:
    inner = None


def default_endpoint_guide(config: dict) -> dict[str, str]:
    def example(address: str) -> str:
        return f"请按页面接入指引填写，例如 `{address}`。"

    return {
        "http": example(config["otlp"]["http_endpoint"]),
        "host_port": example(config["otlp"]["http_endpoint_without_schema"]),
        "logs": example(config["otlp"]["http_endpoint"] + "/v1/logs"),
        "push": example(config["custom"]["http"]),
        "prometheus": example(config["custom"]["sdk"]),
    }


def get_context(scope: str) -> dict:
    context = base.FieldManager.get_context(scope)
    # 共用模板可能先于环境专属变量同步，示例地址始终取自当前环境。
    if "endpoint_guide" not in context:
        context["endpoint_guide"] = default_endpoint_guide(context["access_config"])
    return context
