"""Smoke tests for bkmonitor-llm-sdk package initialization."""

import bkm_llm_sdk


def test_package_version() -> None:
    assert bkm_llm_sdk.__version__ == "0.2.4"
