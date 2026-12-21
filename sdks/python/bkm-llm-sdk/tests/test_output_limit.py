# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

import json

from bkm_llm_sdk import normalize_attributes

KEY = "gen_ai.output.messages"
FLAG = "bk.gen_ai.output.messages.truncated"


def test_preserve_text_and_tool_after_long_reasoning() -> None:
    answer = {"type": "text", "content": '最终回答："好"\n' * 5}
    tool = {"type": "tool_call", "arguments": {"a": "北京"}}
    thought = {"type": "reasoning", "content": '中"\n' * 500}
    raw = json.dumps([{"role": "assistant", "parts": [thought, answer, tool]}])
    attrs = normalize_attributes({KEY: raw}, max_content_length=270)
    parts = json.loads(attrs[KEY])[0]["parts"]
    assert parts[1:] == [answer, tool]
    assert parts[0]["content"] and thought["content"].startswith(parts[0]["content"])
    assert len(attrs[KEY]) <= 270
    assert attrs[FLAG] is True


def test_answer_fits_only_without_reasoning_shell() -> None:
    answer = {"type": "text", "content": "最终答案"}
    thought = {"type": "reasoning", "content": "x" * 100}
    raw = json.dumps([{"role": "assistant", "parts": [thought, answer]}])
    attrs = normalize_attributes({KEY: raw}, max_content_length=80)
    assert json.loads(attrs[KEY])[0]["parts"] == [answer]
    assert attrs[FLAG] is True


def test_preserve_compactable_output_and_respect_capture_policy() -> None:
    raw = json.dumps([{"role": "assistant", "parts": [{"type": "text", "content": "答复"}]}], indent=4)
    attrs = normalize_attributes({KEY: raw}, max_content_length=75)
    assert json.loads(attrs[KEY]) == json.loads(raw)
    assert FLAG not in attrs
    assert normalize_attributes({KEY: raw}, max_content_length=2) == {FLAG: True}
    assert normalize_attributes({KEY: raw}, capture_content=False, max_content_length=2) == {}
    assert normalize_attributes({KEY: raw}) == {KEY: raw}


def test_multiple_reasoning_parts_share_remaining_space() -> None:
    parts = [
        {"type": "reasoning", "content": "a" * 10},
        {"type": "text", "content": "first"},
        {"type": "thinking", "text": "z" * 500},
        {"type": "text", "content": "second"},
    ]
    raw = json.dumps([{"role": "assistant", "parts": parts}])
    attrs = normalize_attributes({KEY: raw}, max_content_length=220)
    result = json.loads(attrs[KEY])[0]["parts"]
    assert result[:2] == parts[:2] and result[-1] == parts[-1]
    assert 0 < len(result[2]["text"]) < 500
    assert len(attrs[KEY]) == 220
    assert attrs[FLAG] is True
