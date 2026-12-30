# -*- coding: utf-8 -*-
# Tencent is pleased to support the open source community by making 蓝鲸智云 - 监控平台 (BlueKing - Monitor) available.
# Copyright (C) 2017-2025 Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://opensource.org/licenses/MIT
# Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
# an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.


import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jinja2 import UndefinedError
from main import DocsConfig, render_docs
from render_examples import copy_example_docs, render_example_templates


class RenderExamplesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)

    @staticmethod
    def write(name: str, body: str = "") -> Path:
        path = Path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        return path

    def test_inner_overrides_shared_only_in_inner_docs(self):
        shared = self.write("templates/common/index.md", "[link](url)")
        private = self.write("templates/inner/common/index.md", "internal")
        image = self.write("templates/inner/common/logo.png", "image")
        configs = [DocsConfig(env, {}, f"docs/{env}") for env in ("open", "inner")]
        with (
            patch("main.get_docs_config_from_env", return_value=configs),
            patch("main.get_all_template_paths", return_value=map(str, [private, image, shared])),
            patch("main.render_examples") as examples,
        ):
            render_docs()
        examples.assert_called_once_with(Path("docs/inner"), {})
        self.assertEqual(shared.read_text(), '<a href="url" target="_blank">link</a>')
        self.assertEqual(Path("docs/open/common/index.md").read_text(), shared.read_text())
        self.assertEqual(Path("docs/inner/common/index.md").read_text(), "internal")
        self.assertEqual(Path("docs/inner/common/logo.png").read_bytes(), image.read_bytes())
        self.assertFalse(Path("docs/open/common/logo.png").exists())
        self.assertFalse(Path("docs/inner/inner").exists())

    def test_only_registered_examples_are_copied(self):
        with patch("render_examples.shutil.copyfile") as copy:
            copy_example_docs(Path("docs"), Path("examples"))
        targets = {call.args[1] for call in copy.call_args_list}
        self.assertIn(Path("examples/java-examples/spring-boot-starter/README.md"), targets)
        self.assertIn(Path("examples/events/curl/README.md"), targets)
        self.assertNotIn(Path("examples/metrics/sdks/curl/README.md"), targets)
        self.assertNotIn(Path("examples/go-examples/trpc-agent-go/README.md"), targets)

    def test_readme_preserves_links_and_rejects_missing_values(self):
        template = self.write("examples/go-examples/inner/demo/README.md.j2", "[link](url) {{ guide.http }}\n")
        other = self.write("examples/go-examples/demo/README.md.j2", "{{ missing }}")
        output = template.with_suffix("")
        render_example_templates(Path("examples"), {"guide": {"http": "example"}})
        with self.assertRaises(UndefinedError):
            render_example_templates(Path("examples"), {"guide": {}})
        self.assertEqual(output.read_bytes(), b"[link](url) example\n")
        self.assertFalse(other.with_suffix("").exists())
