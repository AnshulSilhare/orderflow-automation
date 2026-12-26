"""Counts how many of the 40 test notes get the right reason:  python tests/check_notes.py

The notes were made with AI help, and every label was checked by the author of this project before any AI answer was seen.
They are used only here, never in the prompt or the keywords. The AI part runs only if GEMINI_API_KEY and GEMINI_MODEL are set.
"""
import csv
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import ai_reason  # noqa: E402

FILE = Path(__file__).with_name("orderflow_notes.csv")
PAUSE = 5  # seconds between two AI calls, because the free plan allows only some calls in a minute


def test_notes():
    with FILE.open(newline="", encoding="utf-8-sig") as f:
        return [(row["note"], row["reason"]) for row in csv.DictReader(f)]


test_notes.__test__ = False  # a helper, not a test


def count(name, answers):
    right = sum(got == label for _, label, got in answers)
    print(f"{name}: {right} of {len(answers)} right")
    for note, label, got in answers:
        if got != label:
            print(f"  {note!r}: label {label}, got {got}")
    return right


def main():
    notes = test_notes()
    count("Keywords", [(note, label, ai_reason.by_keywords([note]).reason_code) for note, label in notes])
    ai_reason.CALLS_PER_HOUR = len(notes)
    answers = []
    for i, (note, label) in enumerate(notes):
        try:
            got = ai_reason.checked(ai_reason.ask_gemini([note], "Not given", 0), [note]).reason_code
        except ai_reason.NoAnswer as problem:
            if i == 0:
                return print(f"AI: not run, so there is no AI result. {problem}")
            got = f"no answer ({problem})"  # counts as not right, and is shown
        answers.append((note, label, got))
        time.sleep(PAUSE)
    count("AI", answers)


if __name__ == "__main__":
    main()
