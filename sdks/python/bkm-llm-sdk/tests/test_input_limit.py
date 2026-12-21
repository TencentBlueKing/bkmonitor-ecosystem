# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

import json

from bkm_llm_sdk import normalize_attributes

KEY = "gen_ai.input.messages"
FLAG = "bk.gen_ai.input.messages.truncated"


def test_keep_recent_tool_exchange_in_order() -> None:
    recent = [
        {"role": "assistant", "parts": [{"type": "tool_call", "id": "a", "arguments": {"q": "天气"}}]},
        {"role": "tool", "parts": [{"type": "tool_call_response", "id": "a", "response": "晴"}]},
    ]
    raw = json.dumps([{"role": "system", "content": "old" * 500}, *recent])
    limit = len(json.dumps(recent, ensure_ascii=False, separators=(",", ":")))
    attrs = normalize_attributes({KEY: raw}, max_content_length=limit)
    assert len(attrs[KEY]) == limit
    assert json.loads(attrs[KEY]) == recent
    assert attrs[FLAG] is True


def test_single_long_message_keeps_escaped_tail() -> None:
    text = '前文"\n' * 100 + "最新结果"
    raw = json.dumps([{"role": "tool", "parts": [{"type": "tool_call_response", "response": text}]}])
    attrs = normalize_attributes({KEY: raw}, max_content_length=100)
    tail = json.loads(attrs[KEY])[0]["parts"][0]["response"]
    assert text.endswith(tail) and tail.endswith("最新结果")
    assert len(attrs[KEY]) <= 100
    assert attrs[FLAG] is True


def test_no_input_loss_on_compaction_or_when_capture_disabled() -> None:
    raw = json.dumps([{"role": "user", "content": "你好"}], indent=4)
    attrs = normalize_attributes({KEY: raw}, max_content_length=40)
    assert json.loads(attrs[KEY]) == json.loads(raw)
    assert FLAG not in attrs
    assert normalize_attributes({KEY: raw}, max_content_length=3) == {FLAG: True}
    assert normalize_attributes({KEY: raw}, capture_content=False, max_content_length=3) == {}
    assert normalize_attributes({KEY: raw}) == {KEY: raw}


def test_structured_input_preserves_tool_identity() -> None:
    part = {"type": "tool_call", "id": "c1", "arguments": {"query": "a" * 200}}
    raw = json.dumps([{"role": "assistant", "parts": [part]}])
    attrs = normalize_attributes({KEY: raw}, max_content_length=120)
    kept = json.loads(attrs[KEY])[0]["parts"][0]
    assert kept["id"] == "c1"
    assert kept["arguments"]["query"]
    assert len(attrs[KEY]) <= 120
    assert attrs[FLAG] is True
