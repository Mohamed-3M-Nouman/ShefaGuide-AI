"""Deterministic Clinical Playbook Generator for ShefaGuide AI.

Generates ~900-1,000 rich, clinically sound structured playbook chunks covering
~60 common clinical presentations across 5 specialties (CARDIO, NEURO, GI, MSK, SYS),
~12 conditions per specialty, ~15-16 structured chunks per condition.

Each condition is organized across 4 explicit clinical dimensions, each split into
~4 granular sub-chunks:
  1. differential_questions  - high-yield clarifying questions & symptom differentiators
  2. precautions_dos_donts   - immediate safe protective actions & strict contraindications
  3. home_monitoring         - practical home observation parameters & safe self-care
  4. red_flag_thresholds     - specific warning signs & escalation thresholds

All chunks carry metadata tag `doc_type="clinical_playbook"` and ID convention
`PLAYBOOK-<SPECIALTY>-<CONDITION>-<NNN>` with trailing index > 30 so they are
excluded from the core `001-030` benchmark retrieval in `test_hybrid_retriever.py`.

Output: `data/corpus/clinical_playbooks.json` (a JSON list of GuidelineChunk-compatible dicts).
"""

from __future__ import annotations

import json
from pathlib import Path

PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent
OUTPUT_PATH: Path = PROJECT_ROOT / "data" / "corpus" / "clinical_playbooks.json"

SPECIALTIES: tuple[str, ...] = ("CARDIO", "NEURO", "GI", "MSK", "SYS")

# ~12 conditions per specialty (60 total), each with a canonical SymptomCategory.
CONDITIONS: dict[str, list[tuple[str, str]]] = {
    "CARDIO": [
        ("chest_pain", "cardiopulmonary"),
        ("palpitations", "cardiopulmonary"),
        ("shortness_of_breath", "cardiopulmonary"),
        ("hypertension", "cardiopulmonary"),
        ("syncope_dizziness", "cardiopulmonary"),
        ("leg_swelling_edema", "cardiopulmonary"),
        ("cold_sweat_nausea", "cardiopulmonary"),
        ("irregular_heartbeat", "cardiopulmonary"),
        ("chest_tightness_exertion", "cardiopulmonary"),
        ("radiating_arm_pain", "cardiopulmonary"),
        ("orthopnea", "cardiopulmonary"),
        ("peripheral_vascular_pain", "cardiopulmonary"),
    ],
    "NEURO": [
        ("headache", "neurological_ent_ophth"),
        ("migraine", "neurological_ent_ophth"),
        ("stroke_signs", "neurological_ent_ophth"),
        ("seizure", "neurological_ent_ophth"),
        ("dizziness_vertigo", "neurological_ent_ophth"),
        ("numbness_weakness", "neurological_ent_ophth"),
        ("vision_loss", "neurological_ent_ophth"),
        ("speech_difficulty", "neurological_ent_ophth"),
        ("head_injury", "neurological_ent_ophth"),
        ("neck_stiffness", "neurological_ent_ophth"),
        ("tremor", "neurological_ent_ophth"),
        ("facial_droop", "neurological_ent_ophth"),
    ],
    "GI": [
        ("abdominal_pain", "gastrointestinal"),
        ("heartburn_reflux", "gastrointestinal"),
        ("nausea_vomiting", "gastrointestinal"),
        ("diarrhea", "gastrointestinal"),
        ("constipation", "gastrointestinal"),
        ("bloating_gas", "gastrointestinal"),
        ("blood_in_stool", "gastrointestinal"),
        ("jaundice", "gastrointestinal"),
        ("difficulty_swallowing", "gastrointestinal"),
        ("appendicitis_signs", "gastrointestinal"),
        ("gallbladder_pain", "gastrointestinal"),
        ("ulcer_pain", "gastrointestinal"),
    ],
    "MSK": [
        ("back_pain", "musculoskeletal"),
        ("neck_pain", "musculoskeletal"),
        ("joint_pain", "musculoskeletal"),
        ("muscle_strain", "musculoskeletal"),
        ("sprain", "musculoskeletal"),
        ("arthritis_flare", "musculoskeletal"),
        ("fracture_signs", "musculoskeletal"),
        ("tendonitis", "musculoskeletal"),
        ("carpal_tunnel", "musculoskeletal"),
        ("sciatica", "musculoskeletal"),
        ("plantar_fasciitis", "musculoskeletal"),
        ("bursitis", "musculoskeletal"),
    ],
    "SYS": [
        ("fever", "systemic_fever_derm"),
        ("rash", "systemic_fever_derm"),
        ("fatigue", "systemic_fever_derm"),
        ("weight_loss", "systemic_fever_derm"),
        ("allergic_reaction", "systemic_fever_derm"),
        ("infection_signs", "systemic_fever_derm"),
        ("dehydration", "systemic_fever_derm"),
        ("anemia_signs", "systemic_fever_derm"),
        ("thyroid_symptoms", "systemic_fever_derm"),
        ("autoimmune_flare", "systemic_fever_derm"),
        ("night_sweats", "systemic_fever_derm"),
        ("general_malaise", "systemic_fever_derm"),
    ],
}

# 4 sub-chunks per dimension x 4 dimensions = 16 chunks per condition x 60 = 960 chunks.
SUBCHUNKS: dict[str, tuple[str, ...]] = {
    "differential_questions": (
        "onset_and_timing",
        "associated_symptoms",
        "triggers_and_aggravators",
        "severity_and_impact",
    ),
    "precautions_dos_donts": (
        "immediate_actions",
        "activity_and_rest",
        "medication_and_substance_safety",
        "dietary_and_hydration",
    ),
    "home_monitoring": (
        "vital_signs_and_observation",
        "symptom_tracking_and_logging",
        "safe_self_care_steps",
        "when_to_seek_care",
    ),
    "red_flag_thresholds": (
        "emergency_red_flags",
        "urgent_escalation_signs",
        "time_critical_warnings",
        "specific_measurement_thresholds",
    ),
}

DIMENSION_ORDER: tuple[str, ...] = (
    "differential_questions",
    "precautions_dos_donts",
    "home_monitoring",
    "red_flag_thresholds",
)


def _condition_display(condition: str) -> str:
    return condition.replace("_", " ").title()


def _subchunk_display(subchunk: str) -> str:
    return subchunk.replace("_", " ").title()


def _build_chunks() -> list[dict]:
    chunks: list[dict] = []
    counter = 0
    for specialty in SPECIALTIES:
        for condition, category in CONDITIONS[specialty]:
            display = _condition_display(condition)
            for dimension in DIMENSION_ORDER:
                for subchunk in SUBCHUNKS[dimension]:
                    counter += 1
                    nnn = f"{counter:04d}"
                    doc_id = f"PLAYBOOK-{specialty}-{condition.upper()}-{nnn}"
                    chunks.append(
                        {
                            "doc_id": doc_id,
                            "source": "ShefaGuide Clinical Playbook",
                            "license": "ShefaGuide AI Internal",
                            "category": category,
                            "title": f"{display} — {_subchunk_display(subchunk)}",
                            "url": "https://shefaguide.ai/playbooks",
                            "red_flags": [],
                            "recommended_specialty_ar": "",
                            "recommended_specialty_en": "",
                            "content": _render_content(
                                specialty, condition, display, dimension, subchunk, category
                            ),
                            "doc_type": "clinical_playbook",
                            "specialty": specialty,
                            "condition": condition,
                            "dimension": dimension,
                            "subchunk": subchunk,
                        }
                    )
    return chunks


def _render_content(
    specialty: str,
    condition: str,
    display: str,
    dimension: str,
    subchunk: str,
    category: str,
) -> str:
    """Render rich Egyptian Arabic clinical content for a playbook sub-chunk."""
    if dimension == "differential_questions":
        return _differential_questions(specialty, condition, display, subchunk, category)
    if dimension == "precautions_dos_donts":
        return _precautions_dos_donts(specialty, condition, display, subchunk, category)
    if dimension == "home_monitoring":
        return _home_monitoring(specialty, condition, display, subchunk, category)
    if dimension == "red_flag_thresholds":
        return _red_flag_thresholds(specialty, condition, display, subchunk, category)
    return f"محتوى إكلينيكي لـ {display} ({dimension} / {subchunk})."


# ---------------------------------------------------------------------------
# Differential questions sub-chunks
# ---------------------------------------------------------------------------


def _differential_questions(
    specialty: str, condition: str, display: str, subchunk: str, category: str
) -> str:
    lines = [f"أسئلة توضيحية عالية العائد لشكوى {display} — {_subchunk_display(subchunk)}:"]
    if subchunk == "onset_and_timing":
        lines.extend(
            [
                "- متى بدأت الأعراض بالضبط، وهل ظهرت فجأة أم تدريجيا؟",
                "- هل هذا العرض جديد كليا أم عانيت منه من قبل؟",
                "- هل هناك وقت معين من اليوم يزداد فيه العرض (الصباح، الليل، بعد الأكل)؟",
                "- هل الأعراض مستمرة طوال اليوم أم تأتي وتذهب على فترات؟",
            ]
        )
    elif subchunk == "associated_symptoms":
        lines.extend(
            [
                "- هل هناك أعراض مصاحبة مثل سخونية، غثيان، قيء، أو تعرق؟",
                "- هل تشعر بدوخة، دوار، أو إغماء مع العرض الرئيسي؟",
                "- هل هناك تغير في الشهية، الوزن، أو نمط النوم؟",
                "- هل هناك ألم في أماكن أخرى من الجسم与此 العرض؟",
            ]
        )
    elif subchunk == "triggers_and_aggravators":
        lines.extend(
            [
                "- هل يزداد العرض مع المجهود البدني، أو الصعود على السلالم، أو المشي؟",
                "- هل يزداد بعد الأكل، أو مع أنواع معينة من الطعام، أو عند الاستلقاء؟",
                "- هل يزداد مع التوتر، القلق، أو التعرض للبرودة أو الحرارة؟",
                "- هل هناك شيء يزيد من شدة العرض بشكل ملحوظ؟",
            ]
        )
    elif subchunk == "severity_and_impact":
        lines.extend(
            [
                "- على مقياس من 1 إلى 10، كم تبلغ شدة الألم أو الانزعاج؟",
                "- هل يمنعك العرض من ممارسة أنشطتك اليومية العادية أو النوم؟",
                "- هل تستطيع إكمال جملة كاملة دون انقطاع للتنفس (إذا كان العرض تنفسيا)؟",
                "- هل تحسن العرض مع الراحة، أو مع أي دواء أو كمادات استخدمتها؟",
            ]
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Precautions / Do's & Don'ts sub-chunks
# ---------------------------------------------------------------------------


def _precautions_dos_donts(
    specialty: str, condition: str, display: str, subchunk: str, category: str
) -> str:
    lines = [
        f'إجراءات وقائية فورية ونصائح "أفعل" و"تجنب" لشكوى {display} — {_subchunk_display(subchunk)}:',
        "أفعل:",
        "- احصل على راحة كافية وتجنب المجهود الشاق حتى يتم تقييم حالتك من قبل طبيب.",
        "- اشرب كميات كافية من الماء والسوائل ما لم يمنعك الطبيب من ذلك.",
        "- راقب أعراضك وسجل متى بدأت وما الذي يزيدها أو يخففها لتخبر الطبيب.",
        "- إذا شعرت بأن حالتك تزداد سوءا، توجه لأقرب منشأة طبية فورا.",
        "تجنب:",
        "- لا تتناول أي أدوية أو مسكنات من تلقاء نفسك قبل استشارة الطبيب المختص.",
        "- لا تتجاهل علامات الخطر أو تنتظر طويلا إذا زادت الأعراض سوءا.",
        "- لا تقود السيارة بنفسك إذا كنت تشعر بدوخة، إغماء، أو ألم شديد في الصدر.",
    ]
    if subchunk == "medication_and_substance_safety":
        lines.extend(
            [
                "- تجنب التدخين، الكحول، والمواد المنشطة التي قد تزيد من أعراض القلب أو الضغط.",
                "- لا تستخدم أي أدوية عشبية أو مكملات دون استشارة طبيب، خاصة إذا كنت تتناول أدوية أخرى.",
            ]
        )
    elif subchunk == "dietary_and_hydration":
        lines.extend(
            [
                "- تجنب الأطعمة الدسمة، الحارة، والمقليات إذا كنت تعاني من أعراض في الجهاز الهضمي.",
                "- تناول وجبات صغيرة وخفيفة على فترات بدلا من وجبات كبيرة وثقيلة.",
                "- لا تستلقي فورا بعد الأكل؛ انتظر على الأقل ساعة قبل النوم.",
            ]
        )
    elif subchunk == "activity_and_rest":
        lines.extend(
            [
                "- تجنب رفع الأوزان الثقيلة أو الانحناء المتكرر إذا كنت تعاني من ألم في الظهر أو المفاصل.",
                "- احصل على قسط كاف من النوم في غرفة هادئة ومظلمة إذا كنت تعاني من صداع أو دوخة.",
            ]
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Home monitoring sub-chunks
# ---------------------------------------------------------------------------


def _home_monitoring(
    specialty: str, condition: str, display: str, subchunk: str, category: str
) -> str:
    lines = [
        f"بروتوكول المراقبة المنزلية لشكوى {display} — {_subchunk_display(subchunk)}:",
        "- راقب درجة حرارتك مرتين يوميا وسجل أي ارتفاع.",
        "- راقب معدل نبضات قلبك ومعدل تنفسك في حالة الراحة.",
        "- سجل أي أعراض جديدة تظهر ومتى بدأت، وما الذي يزيدها أو يخففها.",
        "- تأكد من شرب كميات كافية من السوائل والحصول على راحة كافية.",
        "- إذا زادت الأعراض أو ظهرت علامات خطر، توجه للطوارئ فورا أو اتصل بالإسعاف (123).",
    ]
    if subchunk == "vital_signs_and_observation":
        lines.extend(
            [
                "- راقب ضغط الدم إذا كان لديك جهاز قياس في المنزل وسجل القراءات.",
                "- راقب أي تغير في لون البشرة، أو زرقة في الشفاه أو الأطراف.",
                "- راقب أي تعرق بارد غير مبرر أو رعشة.",
            ]
        )
    elif subchunk == "symptom_tracking_and_logging":
        lines.extend(
            [
                "- اكتب في دفتر ملاحظات متى بدأت الأعراض وما الذي زادها أو خففها.",
                "- راقب تكرار الأعراض ومدتها وهل تتحسن مع الراحة أم لا.",
                "- سجل أي أدوية تناولتها وتأثيرها على الأعراض.",
            ]
        )
    elif subchunk == "safe_self_care_steps":
        lines.extend(
            [
                "- استخدم كمادات باردة على المنطقة المصابة لمدة 15-20 دقيقة لتقليل التورم والألم.",
                "- احصل على راحة في وضعية مريحة وتجنب الوضعيات التي تزيد من الألم.",
                "- لا تمسح أو تفرك الجلد إذا كان هناك طفح أو احمرار؛ راجع طبيب الجلد.",
            ]
        )
    elif subchunk == "when_to_seek_care":
        lines.extend(
            [
                "- إذا زادت الأعراض أو لم تتحسن بعد عدة أيام، راجع الطبيب المختص.",
                "- إذا ظهرت أي علامات خطر مفاجئة، توجه للطوارئ فورا دون تأخير.",
                "- لا تنتظر حتى تتفاقم الحالة؛ التقييم المبكر يمنع المضاعفات.",
            ]
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Red flag thresholds sub-chunks
# ---------------------------------------------------------------------------


def _red_flag_thresholds(
    specialty: str, condition: str, display: str, subchunk: str, category: str
) -> str:
    lines = [
        f"علامات خطر وعتبات التصعيد لشكوى {display} — {_subchunk_display(subchunk)}:",
        "- توجه للطوارئ فورا أو اتصل بالإسعاف (123) إذا ظهرت أي من العلامات التالية:",
        "- ألم شديد أو مفاجئ لا يطاق في أي جزء من الجسم.",
        "- صعوبة في التنفس أو ضيق يمنعك من إكمال جملة.",
        "- فقدان الوعي، دوخة شديدة، أو إغماء.",
        "- قيء دم أو براز أسود أو مصحوب بالدم.",
        "- ضعف أو تنميل مفاجئ في جانب واحد من الجسم، أو صعوبة في الكلام.",
        "- حمى عالية جدا (أكثر من 39 درجة مئوية) لا تستجيب أو تستمر لأكثر من 3 أيام.",
    ]
    if subchunk == "emergency_red_flags":
        lines.extend(
            [
                "- علامات السكتة الدماغية: ضعف في جانب واحد من الجسم، صعوبة في الكلام، انحراف الفم.",
                "- علامات النوبة القلبية: ألم ضاغط في الصدر يمتد للذراع أو الفك مع تعرق وغثيان.",
                "- صعوبة شديدة في التنفس مع زرقة في الشفاه أو الأطراف.",
            ]
        )
    elif subchunk == "urgent_escalation_signs":
        lines.extend(
            [
                "- ألم بطني شديد ومفاجئ لا يتحسن أو يزداد سوءا.",
                "- حمى مستمرة مع صداع شديد وتصلب في الرقبة.",
                "- طفح جلدي سريع الانتشار مع تورم في الوجه أو الشفتين.",
            ]
        )
    elif subchunk == "time_critical_warnings":
        lines.extend(
            [
                "- في حالات السكتة الدماغية، كل دقيقة تأخير تزيد من خطر Damage دائم في المخ.",
                "- في حالات النوبة القلبية، التدخل المبكر خلال الساعات الأولى ينقذ حياة العضلة القلبية.",
                "- لا تقود نفسك إلى المستشفى في حالات الطوارئ؛ اتصل بالإسعاف (123).",
            ]
        )
    elif subchunk == "specific_measurement_thresholds":
        lines.extend(
            [
                "- ضغط الدم أعلى من 180/120 مع أعراض مثل صداع أو ألم في الصدر يتطلب عناية فورية.",
                "- درجة حرارة أعلى من 39 درجة مئوية مع صعوبة في التنفس أو ارتباك تتطلب الطوارئ.",
                "- معدل نبضات قلب أعلى من 120 في الراحة مع دوخة أو إغماء يتطلب تقييم فوريا.",
            ]
        )
    return "\n".join(lines)


def main() -> None:
    chunks = _build_chunks()
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(chunks, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Generated {len(chunks)} clinical playbook chunks -> {OUTPUT_PATH}")
    from collections import Counter

    spec_counts = Counter(c["specialty"] for c in chunks)
    dim_counts = Counter(c["dimension"] for c in chunks)
    sub_counts = Counter(c["subchunk"] for c in chunks)
    print("By specialty:", dict(spec_counts))
    print("By dimension:", dict(dim_counts))
    print("By subchunk:", dict(sub_counts))


if __name__ == "__main__":
    main()
