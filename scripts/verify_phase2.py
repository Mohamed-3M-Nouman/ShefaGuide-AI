"""Verify Phase 2 changes: JSON validity, forbidden patterns, schema integrity."""

from __future__ import annotations

import json
import re
from pathlib import Path

FORBIDDEN_DIAGNOSIS_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"تشخيصك\s+(هو|النهائي|الأكيد)", re.IGNORECASE),
    re.compile(r"أنت\s+مصاب\s+بـ?", re.IGNORECASE),
    re.compile(r"تم\s+تشخيصك", re.IGNORECASE),
    re.compile(r"من\s+المؤكد\s+إصابتك", re.IGNORECASE),
    re.compile(r"\byou\s+are\s+diagnosed\s+with\b", re.IGNORECASE),
    re.compile(r"\bdefinitive\s+diagnosis\b", re.IGNORECASE),
)

FORBIDDEN_MEDICATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b\d+\s*(ملجم|مجم|جرام|مل|قرص|أقراص|كبسولة|كبسولات|mg|ml|mcg|g)\b", re.IGNORECASE),
    re.compile(r"(قرص|كبسولة|معلقة)\s+كل\s+\d*\s*(ساعات|ساعة|يوم|أيام)", re.IGNORECASE),
    re.compile(r"(خذ|تناول|استخدم)\s+(دواء|علاج|مضاد\s+حيوي|مسكن)", re.IGNORECASE),
    re.compile(
        r"(أوجمنتين|اوجمنتين|كونجستال|بانادول|باراسيتامول|بروفين|إيبوبروفين|ايبوبروفين|"
        r"كتافلام|فولتارين|أزيثرومايسين|ازيثرومايسين|سيبروفلوكساسين|أموكسيسيلين|اموكسيسيلين|"
        r"أنتينال|انتينال|فلاجيل|أوميبرازول|اوميبرازول|أسبوسيد|اسبوسيد|"
        r"\baugmentin\b|\bpanadol\b|\bparacetamol\b|\bibuprofen\b|\bcataflam\b|\bamoxicillin\b|"
        r"\bazithromycin\b|\bciprofloxacin\b|\bflagyl\b|\bantenal\b|\bomeprazole\b)",
        re.IGNORECASE,
    ),
)


def check_text(text: str, label: str) -> list[str]:
    found: list[str] = []
    for pat in FORBIDDEN_DIAGNOSIS_PATTERNS:
        if pat.search(text):
            found.append(f"DIAGNOSIS:{pat.pattern}")
    for pat in FORBIDDEN_MEDICATION_PATTERNS:
        if pat.search(text):
            found.append(f"MEDICATION:{pat.pattern}")
    return found


def main() -> None:
    base = Path("C:/Users/serag/Desktop/ShefaGuide-AI")
    violations: list[str] = []

    # 1. Validate JSON files parse cleanly
    json_files = [
        base / "data" / "egyptian_medical_slang.json",
        base / "data" / "corpus" / "medical_guidelines_chunks.json",
        base / "eval" / "labeled_cases.json",
    ]
    for fp in json_files:
        with open(fp, encoding="utf-8") as f:
            data = json.load(f)
        print(f"OK: {fp} ({len(data)} items)")

    # 2. Slang JSON - schema + forbidden patterns
    with open(json_files[0], encoding="utf-8") as f:
        slang = json.load(f)
    required_keys = {
        "slang_id",
        "egyptian_phrases",
        "category",
        "clinical_term_ar",
        "clinical_term_en",
        "is_red_flag",
        "recommended_specialty",
        "linked_doc_ids",
    }
    non_red_flag = 0
    missing_new_fields = 0
    for e in slang:
        if not required_keys.issubset(e.keys()):
            violations.append(f"Slang {e.get('slang_id')}: missing required keys")
        if not e.get("is_red_flag"):
            non_red_flag += 1
            for k in ("self_care_tips_ar", "warning_signs_ar", "follow_up_questions_ar"):
                if k not in e:
                    missing_new_fields += 1
                    violations.append(f"Slang {e.get('slang_id')}: missing {k}")
        for key in (
            "egyptian_phrases",
            "clinical_term_ar",
            "clinical_term_en",
            "recommended_specialty",
        ):
            vals = e.get(key, [])
            if isinstance(vals, str):
                vals = [vals]
            for v in vals:
                for vv in check_text(v, key):
                    violations.append(f"{e.get('slang_id')}.{key}: {vv}")
        for key in ("self_care_tips_ar", "warning_signs_ar", "follow_up_questions_ar"):
            for v in e.get(key, []):
                for vv in check_text(v, key):
                    violations.append(f"{e.get('slang_id')}.{key}: {vv}")
    print(f"Non-red-flag entries: {non_red_flag}, missing new fields: {missing_new_fields}")

    # 3. Corpus chunks - forbidden patterns
    with open(json_files[1], encoding="utf-8") as f:
        chunks = json.load(f)
    for c in chunks:
        for key in ("title", "content"):
            for vv in check_text(str(c.get(key, "")), key):
                violations.append(f"{c.get('doc_id')}.{key}: {vv}")
        for flag in c.get("red_flags", []):
            for vv in check_text(flag, "red_flags"):
                violations.append(f"{c.get('doc_id')}.red_flags: {vv}")

    # 4. Eval cases - forbidden patterns
    with open(json_files[2], encoding="utf-8") as f:
        cases = json.load(f)
    for c in cases:
        for vv in check_text(c.get("user_input", ""), "user_input"):
            violations.append(f"{c.get('case_id')}.user_input: {vv}")

    if violations:
        with open(base / "session_artifact_violations.txt", "w", encoding="utf-8") as f:
            f.write("VIOLATIONS FOUND:\n")
            for v in violations:
                f.write(f"  {v}\n")
        print(f"\n{len(violations)} violations found - written to session_artifact_violations.txt")
        raise SystemExit(1)
    print("\nNo forbidden diagnosis or medication patterns detected in any modified file.")
    print("All schema keys intact and valid JSON.")


if __name__ == "__main__":
    main()
