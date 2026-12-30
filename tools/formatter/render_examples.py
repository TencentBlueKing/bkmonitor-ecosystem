# -*- coding: utf-8 -*-
# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.


import shutil
from pathlib import Path

from jinja2 import Environment, StrictUndefined


def copy_example_docs(docs: Path, examples: Path, mappings: list[list[str]]) -> None:
    docs, examples = docs.resolve(), examples.resolve()
    sources: dict[Path, Path] = {}
    for target, source in mappings:
        readme = (examples / target / "README.md").resolve()
        document = (docs / source).resolve()
        if not readme.is_relative_to(examples) or not document.is_relative_to(docs):
            raise ValueError(f"示例映射超出目录范围：{target} → {source}")
        if readme in sources or readme.with_suffix(".md.j2").exists():
            raise ValueError(f"示例 README 存在多个来源：{target}")
        if not document.is_file() or not readme.parent.is_dir():
            raise FileNotFoundError(f"示例目录或文档不存在：{target} → {source}")
        sources[readme] = document

    for readme, document in sources.items():
        shutil.copyfile(document, readme)


def render_example_templates(examples: Path, context: dict) -> None:
    env = Environment(keep_trailing_newline=True, undefined=StrictUndefined)
    for template in examples.glob("*-examples/inner/*/README.md.j2"):
        content = env.from_string(template.read_text(encoding="utf-8")).render(**context)
        template.with_suffix("").write_text(content, encoding="utf-8")


def render_examples(docs: Path, context: dict) -> None:
    # 仅内部环境安装了文档同步工具依赖的 PyYAML。
    import yaml

    examples = Path("examples")
    config = Path(__file__).with_name("context") / "inner-examples.yaml"
    copy_example_docs(docs, examples, yaml.safe_load(config.read_text(encoding="utf-8")))
    render_example_templates(examples, context)
