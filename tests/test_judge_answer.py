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


def test_summary_reads_every_topic_and_the_saved_numbers():
    say = "3 கிளாஸ், 30 நிமிஷம், 12 குழந்தைங்க, கூட்டல் சொல்லிக் கொடுத்தீங்க"
    answers = {"classes": "3 30", "taught": "Addition", "highlight": "a long story"}
    numbers = {"classes": 3, "minutes_per_class": 30, "children_per_class": 12}
    with patch.object(ai_engine, "_chat_json", return_value={"say": say, "staff_summary": "Three classes."}) as chat:
        result = ai_engine.summarize_call(answers, numbers, "ta-IN")
    assert result == {"say": say, "staff_summary": "Three classes."}
    prompt = chat.call_args.args[0]
    assert "a long story" in prompt and '"classes": 3' in prompt
    assert "Tamil" in prompt and "Never include a name" in prompt and "Never retell a story" in prompt
    assert "which" not in prompt.lower()


def test_summary_rejects_a_recap_that_is_too_long_or_malformed():
    long_say = " ".join(["சொல்லு"] * (ai_engine.MAX_RECAP_WORDS + 1))
    for body in ({"say": long_say, "staff_summary": "x"}, {"say": "short", "staff_summary": None}, {"say": ""}):
        with patch.object(ai_engine, "_chat_json", return_value=body):
            assert ai_engine.summarize_call({}, {}, "ta-IN") is None
    with patch.object(ai_engine, "_chat_json", side_effect=RuntimeError("down")):
        assert ai_engine.summarize_call({}, {}, "kn-IN") is None


def test_confirmation_is_a_yes_or_a_note_for_staff():
    with patch.object(ai_engine, "_chat_json", return_value={"confirmed": True}) as chat:
        assert ai_engine.judge_confirmation("ஆம்", "recap")["confirmed"] is True
    assert "recap" in chat.call_args.args[0]
    with patch.object(ai_engine, "_chat_json", return_value={"confirmed": False, "staff_note": " Retold the story "}):
        result = ai_engine.judge_confirmation("the story was different", "recap")
    assert result == {"confirmed": False, "urgent": False, "staff_note": "Retold the story"}
    with patch.object(ai_engine, "_chat_json", side_effect=RuntimeError("down")):
        assert ai_engine.judge_confirmation("yes", "recap")["confirmed"] is False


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


if __name__ == "__main__":
    test_sarvam_speech_requests_use_v4_models()
    test_new_judge_contract_and_model_pin()
    test_invalid_json_retries_and_invalid_actions_fail_open()
    test_summary_reads_every_topic_and_the_saved_numbers()
    test_summary_rejects_a_recap_that_is_too_long_or_malformed()
    test_confirmation_is_a_yes_or_a_note_for_staff()
    test_highlight_story_is_never_a_number_question()
    print("ALL TESTS PASSED")
