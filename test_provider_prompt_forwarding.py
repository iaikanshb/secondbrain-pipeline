"""Offline test: the Ollama-cloud vision route must forward the prompt.

Temporary fixtures and a faked HTTP boundary only: no provider call, no
network, no endpoint, no live-vault or frozen-checkout access, no install.

The Ollama-cloud vision route used to send its own fixed transcription
prompt, so every role (arbitration, figure description, ...) silently got
a verbatim-transcription request instead of the question it asked.
"""
import unittest
from unittest.mock import Mock, patch

import ground_ocr
import providers


class PromptForwardingTests(unittest.TestCase):
    def _capture(self, prompt, png=b"PNGBYTES"):
        sent = {}

        class Response:
            def raise_for_status(self):
                return None

            def json(self):
                return {"message": {"content": "model answer"}}

        def post(url, json=None, timeout=None):
            sent["url"] = url
            sent["payload"] = json
            return Response()

        with patch.object(ground_ocr.requests, "post", side_effect=post):
            answer = providers._vision_ollama_cloud(prompt, png)
        return answer, sent

    def test_the_callers_prompt_is_forwarded(self):
        answer, sent = self._capture("Describe the axes of this figure.")
        self.assertEqual(answer, "model answer")
        message = sent["payload"]["messages"][0]
        self.assertEqual(message["content"], "Describe the axes of this figure.")
        self.assertNotEqual(message["content"], ground_ocr._VISION_PROMPT)
        self.assertEqual(sent["payload"]["model"], providers.OLLAMA_CLOUD_MODEL)

    def test_the_legacy_default_is_kept_without_an_explicit_prompt(self):
        sent = {}

        class Response:
            def raise_for_status(self):
                return None

            def json(self):
                return {"message": {"content": "transcribed"}}

        def post(url, json=None, timeout=None):
            sent["payload"] = json
            return Response()

        with patch.object(ground_ocr.requests, "post", side_effect=post):
            ground_ocr._ocr_chat(b"PNGBYTES", "some-model")
        self.assertEqual(sent["payload"]["messages"][0]["content"],
                         ground_ocr._VISION_PROMPT)

    def test_the_image_is_still_sent(self):
        _answer, sent = self._capture("any prompt")
        self.assertTrue(sent["payload"]["messages"][0]["images"])


if __name__ == "__main__":
    unittest.main()
