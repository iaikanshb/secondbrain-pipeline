"""json_call's parse ladder: strict first, one retry, repair only when the
salvage carries no serialization debris. Regression for the live failure
where json_repair salvaged a filing response into one note whose body
contained the remaining notes' JSON verbatim (five notes lost inside one
note file)."""
import unittest
from unittest.mock import patch

import gemini_client

LIVE_DEBRIS_BODY = (
    "- **Producer**: writes records.\\nKafka Streams).\", \n"
    "    \"needs_expansion\": false, \n"
    "    \"pages\": [11, 12]\n"
    "  },"  # debris from the next serialized object, glued into the string
)


class JsonCallLadderTests(unittest.TestCase):
    def test_strict_parse_short_circuits(self):
        calls = []

        def fake_text_call(prompt, json_mode=False, timeout=None, **kwargs):
            calls.append(1)
            return '[{"title": "A", "pages": [1]}]'

        with patch.object(gemini_client, "text_call", fake_text_call):
            out = gemini_client.json_call("p")
        self.assertEqual(out, [{"title": "A", "pages": [1]}])
        self.assertEqual(len(calls), 1)  # no retry when strict parse works

    def test_retry_recovers_clean_sample(self):
        samples = [
            '{"title": "A", "body": "broken',  # unparseable
            '[{"title": "A", "body": "fine"}]',  # fresh sample parses
        ]
        calls = []

        def fake_text_call(prompt, json_mode=False, timeout=None, **kwargs):
            calls.append(1)
            return samples.pop(0)

        with patch.object(gemini_client, "text_call", fake_text_call):
            out = gemini_client.json_call("p")
        self.assertEqual(out, [{"title": "A", "body": "fine"}])
        self.assertEqual(len(calls), 2)

    def test_repair_accepts_latex_backslash_salvage(self):
        # The documented live failure json_repair exists for: single backslash
        # LaTeX commands where JSON wants doubled ones. Both samples mangled
        # the same way; the repair is content-preserving, so it is trusted.
        broken = '[{"title": "A", "body": "the $\\\\text{LASSO}$ estimator"}]'

        def fake_text_call(prompt, json_mode=False, timeout=None, **kwargs):
            return broken

        with patch.object(gemini_client, "text_call", fake_text_call):
            out = gemini_client.json_call("p")
        self.assertEqual(out[0]["body"], "the $\\text{LASSO}$ estimator")

    def test_debris_salvage_raises(self):
        def fake_text_call(prompt, json_mode=False, timeout=None, **kwargs):
            return '{"title": "A", "body": "unterminated string...'

        # Simulate exactly what json_repair did live: never raise, return a
        # structure whose string value swallowed the next object's JSON.
        with patch.object(gemini_client, "text_call", fake_text_call), \
             patch.object(gemini_client.json_repair, "loads",
                          lambda s: [{"title": "A",
                                      "body": LIVE_DEBRIS_BODY}]), \
             self.assertRaises(ValueError) as caught:
            gemini_client.json_call("p")
        self.assertIn("serialization debris", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
