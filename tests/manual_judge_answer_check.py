"""
Manual sanity check for ai_engine.judge_answer -- NOT an automated test.
Makes real OpenRouter calls against hand-picked sample transcripts per
weekly survey topic. Check the action, extraction, and native-script spoken line.

Run: python3 tests/manual_judge_answer_check.py
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ai_engine

SAMPLES = [
    ("classes", "3", 0, "ta-IN"),
    ("classes", "3, ஒவ்வொன்றும் 30 நிமிடம்", 1, "ta-IN"),
    ("children", "12", 0, "ta-IN"),
    ("highlight", "இல்லை", 0, "ta-IN"),
    ("classes", "ಮೂರು ತರಗತಿಗಳು, ಒಂದಕ್ಕೆ ಅರ್ಧ ಗಂಟೆ", 0, "kn-IN"),
    ("children", "ಗೊತ್ತಿಲ್ಲ", 0, "kn-IN"),
]

for field, transcript, followup_count, language_code in SAMPLES:
    result = ai_engine.judge_answer(field, transcript, followup_count, language_code)
    print(f"field={field!r} lang={language_code!r} transcript={transcript!r}")
    print(f"  -> {result}")
    print()
