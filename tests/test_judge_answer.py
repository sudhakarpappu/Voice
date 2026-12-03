import sys
import os
import base64
import json
from email import policy
from email.parser import BytesParser
from unittest.mock import patch, MagicMock

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ai_engine


def test_sarvam_speech_requests_use_v4_models():
    pcm = b"\x01\x00" * 160
    wav = ai_engine.audio_utils.add_wav_header(pcm)
    requests = []

    def respond(request):
        requests.append(request)
        if request.url.path == "/speech-to-text":
            return httpx.Response(200, json={"transcript": "12"})
        return httpx.Response(200, json={
            "request_id": "test",
            "audios": [base64.b64encode(wav).decode()],
        })

    with httpx.Client(transport=httpx.MockTransport(respond)) as http_client:
        client = ai_engine.SarvamAI(api_subscription_key="fake", httpx_client=http_client)
        with patch.object(ai_engine, "sarvam_client", client), patch.object(ai_engine, "STT_MODE", "codemix"):
            for language, speaker in (
                ("ta-IN", "gokul_ta_narration"),
                ("kn-IN", "chetan_kn_conversation"),
            ):
                requests.clear()
                assert ai_engine.speech_to_text(pcm, language) == "12"
                stt_request = requests[0]
                content_type = stt_request.headers["content-type"].encode()
                form = BytesParser(policy=policy.default).parsebytes(
                    b"Content-Type: " + content_type + b"\r\n\r\n" + stt_request.content
                )
                fields = {
                    part.get_param("name", header="Content-Disposition"): part.get_payload(decode=True)
                    for part in form.iter_parts()
                }
                assert stt_request.url.path == "/speech-to-text"
                assert fields["model"] == b"saaras:v4", fields["model"]
                assert fields["mode"] == b"codemix"
                assert fields["language_code"] == language.encode()
                assert fields["file"] == wav

                assert ai_engine.text_to_speech("12", language) == pcm
                tts_request = requests[1]
                assert tts_request.url.path == "/text-to-speech"
                assert json.loads(tts_request.content) == {
                    "model": "bulbul:v4-flash",
                    "text": "12",
                    "language_code": language,
                    "speaker": speaker,
                    "speech_sample_rate": 8000,
                    "output_audio_codec": "wav",
                }
    print("test_sarvam_speech_requests_use_v4_models PASS")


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
    test_sarvam_speech_requests_use_v4_models()
    test_valid_followup_response()
    test_valid_no_followup_response()
    test_malformed_json_returns_none()
    test_exception_returns_none()
    test_ineligible_field_returns_none_without_calling_llm()
    print("ALL TESTS PASSED")
