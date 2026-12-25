r"""tests/test_format_fit_agent.py - format_fit_agent 純邏輯測試 (mock call_vllm_json)。

在 LineChatEventHandle 目錄執行:
  .venv\Scripts\python.exe -m unittest discover -s tests -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import config  # noqa: E402
from formats import format_fit_agent  # noqa: E402


class _FakeMod:
    DEFAULT_BASE_URL = "http://fake/v1"
    DEFAULT_MODEL = "fake-model"

    def __init__(self, result=None, exc=None):
        self._result = result
        self._exc = exc
        self.calls = []

    def call_vllm_json(self, messages, **kw):
        self.calls.append((messages, kw))
        if self._exc:
            raise self._exc
        return {"result": self._result}


class TestFormatFits(unittest.TestCase):
    def _run(self, mod, **kw):
        with mock.patch.object(format_fit_agent, "_load", return_value=mod), \
             mock.patch.object(config, "FORMAT_FIT_AGENT_TIMEOUT_S", 5):
            return format_fit_agent.format_fits("flex_position_card.py", **kw)

    def test_fit_true(self):
        fit, reason = self._run(_FakeMod(result=(True, "純位置")),
                                question="哪裡?", reply="地址是 ...")
        self.assertEqual((fit, reason), (True, "純位置"))

    def test_fit_false(self):
        fit, reason = self._run(_FakeMod(result=(False, "接送服務")),
                                question="有接送嗎?", reply="有付費接送")
        self.assertEqual((fit, reason), (False, "接送服務"))

    def test_unparseable_returns_none(self):
        fit, _ = self._run(_FakeMod(result=None), question="q", reply="r")
        self.assertIsNone(fit)

    def test_exception_returns_none(self):
        fit, reason = self._run(_FakeMod(exc=OSError("boom")), question="q", reply="r")
        self.assertIsNone(fit)
        self.assertIn("呼叫例外", reason)

    def test_load_failure_returns_none(self):
        with mock.patch.object(format_fit_agent, "_load", return_value=None):
            fit, reason = format_fit_agent.format_fits("flex_position_card.py",
                                                       question="q", reply="r")
        self.assertIsNone(fit)

    def test_no_rule_skips_model(self):
        mod = _FakeMod()
        with mock.patch.object(format_fit_agent, "_load", return_value=mod):
            fit, reason = format_fit_agent.format_fits("flex_general_card.py",
                                                       question="q", reply="r")
        self.assertEqual(fit, True)
        self.assertEqual(mod.calls, [])


class TestParse(unittest.TestCase):
    def test_bare_json(self):
        self.assertEqual(format_fit_agent._parse('{"fit": false, "reason": "x"}'),
                         (False, "x"))

    def test_fenced_json_with_noise(self):
        raw = "好的:\n```json\n{\"fit\": true, \"reason\": \"純位置\"}\n```\n完成"
        self.assertEqual(format_fit_agent._parse(raw), (True, "純位置"))

    def test_missing_fit_returns_none(self):
        self.assertIsNone(format_fit_agent._parse('{"yes": true}'))
        self.assertIsNone(format_fit_agent._parse("no json here"))
        self.assertIsNone(format_fit_agent._parse(""))


if __name__ == "__main__":
    unittest.main()
