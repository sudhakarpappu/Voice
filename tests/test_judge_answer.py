import sys
import os
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ai_engine


def _fake_response(content):
    msg = MagicMock()
    msg.content = content
    choice = MagicMock()
    choice.message = msg
    resp = MagicMock()
    resp.choices = [choice]
    return resp


def test_valid_followup_response():
    with patch.object(ai_engine.openrouter_client.chat, "send",
                       return_value=_fake_response(
                           '{"needs_followup": true, "followup_text": "சரி, இன்னும் குறைச்சு சொல்லுங்க?"}'
                       )):
        result = ai_engine.judge_answer("story", "it was good", 0, "ta-IN")
    assert result == {
        "needs_followup": True,
        "followup_text": "சரி, இன்னும் குறைச்சு சொல்லுங்க?",
    }
    print("test_valid_followup_response PASS")


def test_valid_no_followup_response():
    with patch.object(ai_engine.openrouter_client.chat, "send",
                       return_value=_fake_response('{"needs_followup": false, "followup_text": null}')):
        result = ai_engine.judge_answer("hours", "6 hours", 0, "ta-IN")
    assert result == {"needs_followup": False, "followup_text": None}
    print("test_valid_no_followup_response PASS")


def test_malformed_json_returns_none():
    with patch.object(ai_engine.openrouter_client.chat, "send",
                       return_value=_fake_response("not json at all")):
        result = ai_engine.judge_answer("hours", "6 hours", 0, "ta-IN")
    assert result is None
    print("test_malformed_json_returns_none PASS")


def test_exception_returns_none():
    with patch.object(ai_engine.openrouter_client.chat, "send", side_effect=RuntimeError("boom")):
        result = ai_engine.judge_answer("students", "not sure", 0, "ta-IN")
    assert result is None
    print("test_exception_returns_none PASS")


def test_ineligible_field_returns_none_without_calling_llm():
    with patch.object(ai_engine.openrouter_client.chat, "send") as mock_send:
        result = ai_engine.judge_answer("name", "Shiva", 0, "ta-IN")
    assert result is None
    mock_send.assert_not_called()
    print("test_ineligible_field_returns_none_without_calling_llm PASS")


if __name__ == "__main__":
    test_valid_followup_response()
    test_valid_no_followup_response()
    test_malformed_json_returns_none()
    test_exception_returns_none()
    test_ineligible_field_returns_none_without_calling_llm()
    print("ALL TESTS PASSED")
