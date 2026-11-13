"""json_call's parse ladder: strict first, one retry, repair only when the
salvage carries no serialization debris. Regression for the live failure
where json_repair salvaged a filing response into one note whose body
contained the remaining notes' JSON verbatim (five notes lost inside one
note file)."""
import pytest

import gemini_client

LIVE_DEBRIS_BODY = (
    "- **Producer**: writes records.\\nKafka Streams).\", \n"
    "    \"needs_expansion\": false, \n"
    "    \"pages\": [11, 12]\n"
    "  },"  # debris from the next serialized object, glued into the string
)


def test_strict_parse_short_circuits(monkeypatch):
    calls = []

    def fake_text_call(prompt, json_mode=False):
        calls.append(1)
        return '[{"title": "A", "pages": [1]}]'

    monkeypatch.setattr(gemini_client, "text_call", fake_text_call)
    out = gemini_client.json_call("p")
    assert out == [{"title": "A", "pages": [1]}]
    assert len(calls) == 1  # no retry when strict parse works


def test_retry_recovers_clean_sample(monkeypatch):
    samples = [
        '{"title": "A", "body": "broken',  # unparseable
        '[{"title": "A", "body": "fine"}]',  # fresh sample parses
    ]
    calls = []

    def fake_text_call(prompt, json_mode=False):
        calls.append(1)
        return samples.pop(0)

    monkeypatch.setattr(gemini_client, "text_call", fake_text_call)
    out = gemini_client.json_call("p")
    assert out == [{"title": "A", "body": "fine"}]
    assert len(calls) == 2


def test_repair_accepts_latex_backslash_salvage(monkeypatch):
    # The documented live failure json_repair exists for: single backslash
    # LaTeX commands where JSON wants doubled ones. Both samples mangled
    # the same way; the repair is content-preserving, so it is trusted.
    broken = '[{"title": "A", "body": "the $\\\\text{LASSO}$ estimator"}]'

    def fake_text_call(prompt, json_mode=False):
        return broken

    monkeypatch.setattr(gemini_client, "text_call", fake_text_call)
    out = gemini_client.json_call("p")
    assert out[0]["body"] == "the $\\text{LASSO}$ estimator"


def test_debris_salvage_raises(monkeypatch):
    def fake_text_call(prompt, json_mode=False):
        return '{"title": "A", "body": "unterminated string...'

    monkeypatch.setattr(gemini_client, "text_call", fake_text_call)
    # Simulate exactly what json_repair did live: never raise, return a
    # structure whose string value swallowed the next object's JSON.
    monkeypatch.setattr(
        gemini_client.json_repair, "loads",
        lambda s: [{"title": "A", "body": LIVE_DEBRIS_BODY}])
    with pytest.raises(ValueError, match="serialization debris"):
        gemini_client.json_call("p")
