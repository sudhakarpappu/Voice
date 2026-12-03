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


def test_new_judge_contract_and_model_pin():
    content = json.dumps({
        "action": "clarify", "say": "ஒரு வகுப்பு எவ்வளவு நேரம்?",
        "extracted": {"classes": 3, "minutes_per_class": None, "taught": "out of scope"},
        "staff_note": None,
    })
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={
            "id": "test", "object": "chat.completion", "created": 1, "system_fingerprint": None,
            "model": ai_engine.TARGET_MODEL,
            "choices": [{
                "index": 0, "finish_reason": "stop",
                "message": {"role": "assistant", "content": content},
            }],
        })

    with httpx.Client(transport=httpx.MockTransport(respond)) as http_client:
        client = ai_engine.OpenRouter(api_key="fake", client=http_client)
        with patch.object(ai_engine, "openrouter_client", client):
            result = ai_engine.judge_answer("classes", "3", 0, "ta-IN")
    assert result == {
        "action": "clarify", "say": "ஒரு வகுப்பு எவ்வளவு நேரம்?",
        "extracted": {"classes": 3}, "staff_note": None,
    }
    request, = requests
    assert request["model"] == ai_engine.TARGET_MODEL
    assert request["model"] != "openrouter/free"
    prompt = request["messages"][0]["content"]
    assert 'topic: classes' in prompt and '"3"' in prompt and 'Tamil script' in prompt
    assert 'Kannada script' in ai_engine.build_judge_prompt("children", "12", 0, "kn-IN")


def test_invalid_json_retries_and_invalid_actions_fail_open():
    with patch.object(ai_engine.openrouter_client.chat, "send", side_effect=[
        _fake_response(""), _fake_response('{"action":"accept","extracted":{"children_per_class":12}}'),
    ]) as send:
        assert ai_engine.judge_answer("children", "12", 0, "ta-IN")["extracted"] == {"children_per_class": 12}
    assert send.call_count == 2
    with patch.object(ai_engine.openrouter_client.chat, "send", return_value=_fake_response('{"action":"other"}')):
        assert ai_engine.judge_answer("children", "12", 0, "ta-IN") is None


def test_readback_can_only_correct_the_number_requested():
    with patch.object(ai_engine, "_chat_json", return_value={
        "field": "classes", "value": 4, "confirmed": False,
    }):
        result = ai_engine.judge_readback("4", {"minutes_per_class": 30}, "minutes_per_class")
        assert result["field"] is None and result["value"] is None


def test_summary_uses_both_saved_fields():
    say = "கூட்டல் சொல்லிக் கொடுத்தீங்க, ஒரு குழந்தை தனியா கணக்கு போட்டுச்சு."
    with patch.object(ai_engine, "_chat_json", return_value={"say": say}) as chat:
        result = ai_engine.summarize_details("Addition", "A child solved a sum alone", "ta-IN")
    assert result == say.rstrip(".")
    prompt = chat.call_args.args[0]
    assert "Addition" in prompt and "A child solved a sum alone" in prompt
    assert "Tamil" in prompt and "Never repeat or invent anyone's name" in prompt


def test_highlight_story_is_never_a_number_question():
    story = "ஒரு குழந்தை முதல் முறையாக தனியாக கதை படித்தது"
    prompt = ai_engine.build_judge_prompt("highlight", story, 0, "ta-IN")
    assert "Never ask for a number" in prompt and "Not allowed on this topic" in prompt
    assert "Ask only for a missing number" in ai_engine.build_judge_prompt("classes", "3", 0, "ta-IN")
    assert "Never ask for a number" in ai_engine.build_judge_prompt("taught", "art", 0, "ta-IN")
    asked_again = {
        "action": "clarify", "say": "எத்தனை குழந்தைகள்?",
        "extracted": {"highlight": "A child read a story alone"}, "staff_note": None,
    }
    with patch.object(ai_engine, "_chat_json", return_value=asked_again):
        result = ai_engine.judge_answer("highlight", story, 0, "ta-IN")
    assert result["action"] == "accept"
    assert result["extracted"] == {"highlight": "A child read a story alone"}


def test_summary_compresses_a_story_highlight():
    say = "கூட்டல் சொல்லிக் கொடுத்தீங்க, ஒரு குழந்தை முதல் முறை படிச்சது"
    with patch.object(ai_engine, "_chat_json", return_value={"say": say}) as chat:
        assert ai_engine.summarize_details("Addition", "A child read alone for the first time", "ta-IN") == say
    assert "never retell it" in chat.call_args.args[0] and "at most 5 words" in chat.call_args.args[0]
    too_long = " ".join(["சொல்லு"] * 15)
    with patch.object(ai_engine, "_chat_json", return_value={"say": too_long}):
        assert ai_engine.summarize_details("Addition", "story", "ta-IN") == ""


def test_readback_reports_a_disputed_summary():
    with patch.object(ai_engine, "_chat_json", return_value={"confirmed": False, "other_wrong": True}):
        result = ai_engine.judge_readback("the story was different", {"classes": 3})
    assert result["other_wrong"] is True and result["field"] is None


if __name__ == "__main__":
    test_sarvam_speech_requests_use_v4_models()
    test_new_judge_contract_and_model_pin()
    test_invalid_json_retries_and_invalid_actions_fail_open()
    test_readback_can_only_correct_the_number_requested()
    test_summary_uses_both_saved_fields()
    test_highlight_story_is_never_a_number_question()
    test_summary_compresses_a_story_highlight()
    test_readback_reports_a_disputed_summary()
    print("ALL TESTS PASSED")
