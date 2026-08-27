"""
Manual sanity check for ai_engine.judge_answer -- NOT an automated test.
Makes real OpenRouter calls against hand-picked sample transcripts per
eligible field. Read the output yourself: is needs_followup reasonable,
and is followup_text a natural, correctly-phrased Tamil/Kannada question?

Run: python3 tests/manual_judge_answer_check.py
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ai_engine

SAMPLES = [
    ("hours", "6 hours", 0, "ta-IN"),
    ("hours", "not sure, a few", 0, "ta-IN"),
    ("hours", "ஆறு மணி நேரம்", 0, "ta-IN"),
    ("students", "50", 0, "ta-IN"),
    ("students", "நிறைய பேர் இருக்காங்க", 0, "ta-IN"),
    ("story", "it was good", 0, "ta-IN"),
    (
        "story",
        "நேத்து ஒரு பையன் கடினமான கணக்கை முதல் தடவை தனியா செஞ்சு முடிச்சான், "
        "ரொம்ப சந்தோஷமா இருந்தது",
        0,
        "ta-IN",
    ),
    ("hours", "ಆರು ಗಂಟೆ", 0, "kn-IN"),
    ("students", "ಗೊತ್ತಿಲ್ಲ", 0, "kn-IN"),
]

for field, transcript, followup_count, language_code in SAMPLES:
    result = ai_engine.judge_answer(field, transcript, followup_count, language_code)
    print(f"field={field!r} lang={language_code!r} transcript={transcript!r}")
    print(f"  -> {result}")
    print()
