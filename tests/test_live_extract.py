"""Strict parsing and post-call checks for the live-call extraction."""
import copy
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import live_extract

VALID = {
    "sessions": {"value": 3, "confidence": "high", "quote": "மூணு கிளாஸ் எடுத்தேன்"},
    "children_per_class": {"value": 12, "confidence": "medium", "quote": "பன்னெண்டு பேர் வந்தாங்க"},
    "taught": {"value": "Tamil letters and a counting game", "confidence": "high", "quote": "எழுத்து சொல்லிக் கொடுத்தேன்"},
    "highlight": {"value": "A shy child read a word aloud for the first time.", "confidence": "high", "quote": "முதல் தடவை படிச்சா"},
    "urgent": {"flag": True, "note": "A child has not come for two weeks; family may be moving.", "confidence": "medium", "quote": "ரெண்டு வாரமா வரல"},
    "narrative": "The facilitator held three classes.\nTwelve children came to each.",
    "quotes": ["முதல் தடவை கவிதா படிச்சா"],
    "work_observed": ["teaching letters.", "visiting a family"],
    "missing": [],
    "child_names": ["கவிதா"],
}


def broken(change):
    data = copy.deepcopy(VALID)
    change(data)
    return json.dumps(data, ensure_ascii=False)


def rejects(text):
    try:
        live_extract.parse_extraction(text)
    except ValueError:
        return True
    return False


def test_parse_accepts_the_schema():
    assert live_extract.parse_extraction(json.dumps(VALID, ensure_ascii=False)) == VALID
    nulls = broken(lambda d: d["sessions"].update(value=None, quote=None))
    assert live_extract.parse_extraction(nulls)["sessions"]["value"] is None
    print("test_parse_accepts_the_schema PASS")


def test_parse_rejects_anything_off_schema():
    assert rejects("not json")
    assert rejects("```json\n" + json.dumps(VALID) + "\n```"), "fenced output is not strict JSON"
    assert rejects(None)
    assert rejects("[]")
    assert rejects(broken(lambda d: d.pop("missing")))
    assert rejects(broken(lambda d: d.update(extra=1)))
    assert rejects(broken(lambda d: d["sessions"].update(value="3"))), "number as text"
    assert rejects(broken(lambda d: d["sessions"].update(value=True))), "boolean as number"
    assert rejects(broken(lambda d: d["children_per_class"].update(value=-2)))
    assert rejects(broken(lambda d: d["taught"].update(confidence="certain")))
    assert rejects(broken(lambda d: d["urgent"].update(flag="yes")))
    assert rejects(broken(lambda d: d["missing"].append("pay")))
    assert rejects(broken(lambda d: d["quotes"].append(3)))
    print("test_parse_rejects_anything_off_schema PASS")


def test_schema_is_valid_for_strict_structured_output():
    # Strict mode needs every property required and no additional properties.
    def walk(schema):
        if isinstance(schema, dict) and "properties" in schema:
            assert schema["additionalProperties"] is False
            assert set(schema["required"]) == set(schema["properties"])
            for sub in schema["properties"].values():
                walk(sub)
        if isinstance(schema, dict) and "items" in schema:
            walk(schema["items"])
    walk(live_extract.SCHEMA)
    walk(live_extract.GOALS_SCHEMA)
    print("test_schema_is_valid_for_strict_structured_output PASS")


def test_goal_check_schema_is_strict():
    good = {"covered": {g: False for g in live_extract.GOALS}, "values": {g: None for g in live_extract.GOALS[:4]},
            "urgent_flag": False, "urgent_note": None, "goodbye_said": False}
    assert live_extract.parse_strict(json.dumps(good), live_extract.GOALS_SCHEMA) == good
    bad = json.loads(json.dumps(good))
    bad["covered"]["urgent"] = "no"
    try:
        live_extract.parse_strict(json.dumps(bad), live_extract.GOALS_SCHEMA)
        raise AssertionError("a non-boolean covered value was accepted")
    except ValueError:
        pass
    print("test_goal_check_schema_is_strict PASS")


def test_redact_removes_child_names_everywhere():
    turns = [{"role": "facilitator", "t": 3.0, "text": "முதல் தடவை கவிதா படிச்சா"}]
    assert live_extract.redact(turns, ["கவிதா", " "]) == [{"role": "facilitator", "t": 3.0, "text": "முதல் தடவை [child] படிச்சா"}]
    assert live_extract.redact(VALID, VALID["child_names"])["quotes"] == ["முதல் தடவை [child] படிச்சா"]
    print("test_redact_removes_child_names_everywhere PASS")


def test_review_reasons_cross_check_the_in_call_notes():
    facts = {"sessions": {"value": "3 classes", "quote": ""}, "children_per_class": {"value": "about 15", "quote": ""}}
    reasons = live_extract.review_reasons(VALID, facts, urgent_notes=[])
    assert reasons == [
        "in-call children_per_class='about 15' but extraction has 12",
        "in-call urgent=False but extraction urgent=True",
    ], reasons
    assert live_extract.review_reasons(VALID, {"sessions": {"value": "3", "quote": ""}}, ["child absent"]) == []
    low = json.loads(broken(lambda d: (d["taught"].update(confidence="low"), d["missing"].append("highlight"))))
    assert live_extract.review_reasons(low, {}, ["x"]) == ["missing: highlight", "low confidence: taught"]
    print("test_review_reasons_cross_check_the_in_call_notes PASS")


def test_script_share_measures_language_drift():
    assert live_extract.script_share("சரி, அப்புறம் என்ன ஆச்சு?", "ta") == 1.0
    assert live_extract.script_share("ಸರಿ okay", "kn") == round(3 / 7, 3)  # 3 Kannada code points, 4 Latin
    assert live_extract.script_share("ठीक है ಸರಿ", "kn") < 0.5
    assert live_extract.script_share("3, 4!", "ta") is None
    print("test_script_share_measures_language_drift PASS")


def test_portal_rows_match_the_review_tables():
    turns = [
        {"role": "facilitator", "t": 5.0, "text": "மூணு கிளாஸ்"},
        {"role": "bot", "t": 7.0, "text": "எத்தனை குழந்தைங்க வந்தாங்க?"},
        {"role": "facilitator", "t": 9.0, "text": "பன்னெண்டு"},
        {"role": "bot", "t": 11.0, "text": "சரியா?"},
    ]
    rows = live_extract.portal_rows("sid-1", "completed", "2026-12-04T10:00:00+00:00", "2026-12-04T10:04:00+00:00",
                                    turns, VALID, ["child absent"], ["low confidence: x"])
    assert rows["call_turns"] == [
        {"turn_index": 0, "field": "conversation", "question_text": "", "raw_transcript": "மூணு கிளாஸ்"},
        {"turn_index": 1, "field": "conversation", "question_text": "எத்தனை குழந்தைங்க வந்தாங்க?", "raw_transcript": "பன்னெண்டு"},
        {"turn_index": 2, "field": "conversation", "question_text": "சரியா?", "raw_transcript": ""},
    ]
    assert rows["feedback"] == {"stream_sid": "sid-1", "classes": 3, "students_count": 12,
                                "taught": "Tamil letters and a counting game",
                                "impact_story": "A shy child read a word aloud for the first time."}
    note = rows["calls"]["staff_note"].split("\n")
    assert note[0] == "Call summary: The facilitator held three classes. Twelve children came to each."
    assert note[1:] == ["Urgent: A child has not come for two weeks; family may be moving.",
                        "Work observed: teaching letters; visiting a family",
                        "Quotes: முதல் தடவை கவிதா படிச்சா",
                        "Urgent (in call): child absent", "Review: low confidence: x"]
    assert rows["calls"]["urgent"] is True and rows["calls"]["needs_review"] is True
    failed = live_extract.portal_rows("sid-2", "hard_stop", "a", "b", [], None, [], ["extraction failed"])
    assert failed["feedback"] is None and failed["calls"]["needs_review"] is True
    print("test_portal_rows_match_the_review_tables PASS")


if __name__ == "__main__":
    test_parse_accepts_the_schema()
    test_parse_rejects_anything_off_schema()
    test_schema_is_valid_for_strict_structured_output()
    test_goal_check_schema_is_strict()
    test_redact_removes_child_names_everywhere()
    test_review_reasons_cross_check_the_in_call_notes()
    test_script_share_measures_language_drift()
    test_portal_rows_match_the_review_tables()
    print("ALL TESTS PASSED")
