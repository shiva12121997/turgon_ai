"""Lightweight agent evaluation harness for format compliance, accuracy, and cost."""
import json
from src.agents.semantic_agent import CANONICAL_CATEGORIES, _deterministic_category_map

GOLDEN_CATEGORY_CASES = [
    ("Exterminator", "Pest Control"),
    ("Fire/Safety", "Fire Safety"),
    ("Water/Plumbing", "Plumbing"),
    ("power issue", "Electrical"),
    ("A/C", "HVAC"),
    ("Badge/Access", "Security & Access"),
    ("ELEVATOR", "Elevators & Transport"),
    ("janitorial", "Janitorial & Grounds"),
    ("General Maintenance", "General Maintenance"),
    ("Misc", "Other"),
]


def evaluate_category_taxonomy() -> dict:
    passed = 0
    failures = []
    for raw, expected in GOLDEN_CATEGORY_CASES:
        pred = _deterministic_category_map(raw)
        in_vocab = pred in CANONICAL_CATEGORIES
        if pred == expected and in_vocab:
            passed += 1
        else:
            failures.append({"raw": raw, "expected": expected, "predicted": pred})
    accuracy = round(passed / len(GOLDEN_CATEGORY_CASES), 3)
    return {
        "total_cases": len(GOLDEN_CATEGORY_CASES),
        "passed": passed,
        "accuracy": accuracy,
        "failures": failures,
    }


if __name__ == "__main__":
    report = evaluate_category_taxonomy()
    print(json.dumps(report, indent=2))
    assert report["accuracy"] == 1.0, f"Eval failed: {report}"
