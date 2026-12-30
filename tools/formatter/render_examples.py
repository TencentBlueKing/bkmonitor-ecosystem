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

# 只同步明确复用接入文档的示例，避免覆盖同名的独立 README。
DEMOS = {
    "cpp": ("otlp",),
    "go": ("otlp", "jaeger-client-demo", "jaeger-ot-demo", "trpc-otlp-oteam-open"),
    "java": ("otlp", "otlp-spring-boot-starter", "skywalking-agent"),
    "js": ("otlp", "profiling"),
    "python": ("otlp", "otlp-automatic", "profiling", "patch-profiling", "jaeger-ot-demo"),
    "rust": ("otlp",),
}
DEMO_DIRS = {
    "otlp": "helloworld",
    "otlp-automatic": "helloworld-automatic",
    "otlp-spring-boot-starter": "spring-boot-starter",
}
SDK_LANGUAGES = ("cpp", "go", "java", "python")
HTTP_LANGUAGES = (*SDK_LANGUAGES, "curl")
QUICKSTARTS = (
    ("events/http", "events", HTTP_LANGUAGES),
    ("metrics/http", "metrics/http", HTTP_LANGUAGES),
    ("metrics/sdks", "metrics/sdks", SDK_LANGUAGES),
)


def copy_example_docs(docs: Path, examples: Path) -> None:
    for lang, demos in DEMOS.items():
        for demo in demos:
            target = examples / f"{lang}-examples" / DEMO_DIRS.get(demo, demo)
            shutil.copyfile(docs / lang / demo / "README.md", target / "README.md")

    quickstarts = docs / "cookbook/Quickstarts"
    for section, target_dir, languages in QUICKSTARTS:
        for lang in languages:
            shutil.copyfile(quickstarts / section / f"{lang}.md", examples / target_dir / lang / "README.md")


def render_example_templates(examples: Path, context: dict) -> None:
    env = Environment(keep_trailing_newline=True, undefined=StrictUndefined)
    for template in examples.glob("*-examples/inner/*/README.md.j2"):
        content = env.from_string(template.read_text(encoding="utf-8")).render(**context)
        template.with_suffix("").write_text(content, encoding="utf-8")


def render_examples(docs: Path, context: dict) -> None:
    examples = Path("examples")
    copy_example_docs(docs, examples)
    render_example_templates(examples, context)
