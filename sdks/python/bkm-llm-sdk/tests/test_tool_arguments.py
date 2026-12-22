# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

import json

import pytest

from bkm_llm_sdk import normalize_attributes

KEY = "gen_ai.tool.call.arguments"


def test_nested_python_dict_becomes_json_before_truncation() -> None:
    args = {"name": "O'Brien", "开关": [True, False, None], "nested": {"q": 'a"b\n' * 80}}
    attrs = {KEY: repr(args)}
    assert json.loads(normalize_attributes(attrs)[KEY]) == args
    limited = normalize_attributes(attrs, max_content_length=100)[KEY]
    assert len(limited) <= 100
    assert json.loads(limited)["开关"] == args["开关"]
    assert normalize_attributes(attrs, capture_content=False) == {}
    assert attrs[KEY] == repr(args)


@pytest.mark.parametrize(
    "raw",
    [
        '{"note": "True", "enabled": false}',
        "what's the weather?",
        "{'a': 1, 'a': 2}",
        "{'a': (1, 2)}",
        "{'a': {1: True}}",
        "{'a': float('nan')}",
        "{'a': " + "[" * 300 + "]" * 300 + "}",
        repr({"q": "x" * 20_000}),
    ],
)
def test_other_inputs_unchanged(raw: str) -> None:
    assert normalize_attributes({KEY: raw}) == {KEY: raw}
