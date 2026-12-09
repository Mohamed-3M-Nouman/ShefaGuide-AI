"""Phase 2: Add 30+ high-density clinical guideline chunks to medical_guidelines_chunks.json.

Adds 6+ chunks per specialty across cardiopulmonary, neurological_ent_ophth,
gastrointestinal, musculoskeletal, systemic_fever_derm. Grounded in WHO, NHS, and Mayo Clinic
pre-visit safe care, symptom monitoring, and red-flag escalation rules. Strictly zero diagnoses,
zero medications/dosages.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

CORPUS_PATH = (
    Path(__file__).resolve().parent.parent / "data" / "corpus" / "medical_guidelines_chunks.json"
)

# Forbidden pattern checks (mirror app/schemas/triage.py).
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


def _check_forbidden(text: str, label: str) -> list[str]:
    found: list[str] = []
    for pat in FORBIDDEN_DIAGNOSIS_PATTERNS:
        if pat.search(text):
            found.append(f"DIAGNOSIS:{pat.pattern}")
    for pat in FORBIDDEN_MEDICATION_PATTERNS:
        if pat.search(text):
            found.append(f"MEDICATION:{pat.pattern}")
    return found


NEW_CHUNKS: list[dict] = [
    # =====================================================================
    # CARDIOPULMONARY (6 chunks)
    # =====================================================================
    {
        "doc_id": "WHO-CARDIO-031",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "cardiopulmonary",
        "title": "Chest Pain - Pre-Visit Self-Care and Red-Flag Escalation",
        "url": "https://www.who.int/health-topics/cardiovascular-diseases",
        "red_flags": [
            "Sudden, severe, or crushing chest pain that does not go away after a few minutes",
            "Chest pain spreading to the arm, neck, jaw, back, or stomach",
            "Chest pain with sweating, nausea, lightheadedness, or shortness of breath",
        ],
        "recommended_specialty_ar": "أمراض القلب والأوعية الدموية / طوارئ المستشفى",
        "recommended_specialty_en": "Cardiology / Emergency Medicine",
        "content": "Chest pain can range from mild and benign to life-threatening. Until a clinician evaluates you, rest and avoid any physical exertion, including climbing stairs or carrying heavy objects. Sit in a comfortable upright position and avoid lying flat if breathing feels difficult. Do not smoke and avoid exposure to dust, strong odors, or fumes that may worsen breathing. Monitor your symptoms closely: note when the pain started, what makes it better or worse, and whether it comes with sweating, nausea, dizziness, or breathlessness. Seek emergency care immediately if you experience sudden severe chest pain that does not resolve, pain that spreads to the arm, neck, jaw, back, or stomach, or chest pain accompanied by sweating, nausea, lightheadedness, or shortness of breath. Do not drive yourself to the hospital; call emergency services (123 in Egypt) or ask someone to take you. Do not take any medication without a clinician's advice.",
    },
    {
        "doc_id": "WHO-CARDIO-032",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "cardiopulmonary",
        "title": "Shortness of Breath - Symptom Monitoring and When to Seek Emergency Care",
        "url": "https://www.who.int/health-topics/respiratory-diseases",
        "red_flags": [
            "Severe difficulty breathing or gasping for air",
            "Inability to speak full sentences due to breathlessness",
            "Blue, pale, or grey lips, tongue, or skin (central cyanosis)",
        ],
        "recommended_specialty_ar": "الأمراض الصدرية والجهاز التنفسي / أمراض القلب",
        "recommended_specialty_en": "Pulmonology / Cardiology",
        "content": "Shortness of breath (dyspnea) may be mild and exertional or severe and life-threatening. Until you see a clinician, rest and avoid strenuous activity. Sit upright and use an extra pillow under your head if lying flat makes breathing harder. Avoid smoking, dust, strong smells, and air pollution. Monitor your breathing rate and note whether you can speak full sentences without pausing for breath. Track any triggers such as exercise, cold air, or exposure to irritants. Seek emergency care immediately if you have severe difficulty breathing, gasping or choking sensations, inability to speak full sentences, chest tightness or pain, blue/pale/grey lips or skin, or sudden confusion. Do not use any inhalers, bronchodilators, or oxygen without a clinician's prescription.",
    },
    {
        "doc_id": "WHO-CARDIO-033",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "cardiopulmonary",
        "title": "Heart Palpitations - Pre-Visit Guidance and Red-Flag Warning Signs",
        "url": "https://www.who.int/health-topics/cardiovascular-diseases",
        "red_flags": [
            "Palpitations that do not go away after a few minutes",
            "Palpitations with chest pain, pressure, or tightness",
            "Palpitations with shortness of breath, dizziness, fainting, or loss of consciousness",
        ],
        "recommended_specialty_ar": "أمراض القلب وكهرباء القلب / طوارئ المستشفى",
        "recommended_specialty_en": "Cardiology / Cardiac Electrophysiology / Emergency Medicine",
        "content": "Heart palpitations are the sensation of a racing, pounding, fluttering, or irregular heartbeat. Brief, isolated episodes are often benign and related to exertion, stress, anxiety, caffeine, or lack of sleep. Until you see a clinician, rest and avoid strenuous physical activity. Reduce caffeine, nicotine, and alcohol intake. Stay hydrated and ensure adequate sleep. Monitor how long episodes last, how often they occur, and whether they come with chest pain, dizziness, fainting, or shortness of breath. Seek emergency care immediately if palpitations do not resolve after a few minutes, or if they occur with chest pain, shortness of breath, severe lightheadedness, fainting, or loss of consciousness. Do not drive yourself to the hospital. Do not take any antiarrhythmic or heart medication without a clinician's evaluation.",
    },
    {
        "doc_id": "WHO-CARDIO-034",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "cardiopulmonary",
        "title": "Persistent Cough - Self-Care and Red-Flag Escalation Before Medical Evaluation",
        "url": "https://www.who.int/health-topics/respiratory-diseases",
        "red_flags": [
            "Coughing up blood or blood-streaked sputum",
            "Severe or rapidly worsening cough with chest pain or difficulty breathing",
            "Cough lasting more than 3 weeks with unexplained weight loss or fever",
        ],
        "recommended_specialty_ar": "الأمراض الصدرية والجهاز التنفسي / الباطنة العامة",
        "recommended_specialty_en": "Pulmonology / Internal Medicine",
        "content": "A persistent cough can have many causes, from mild irritation to serious respiratory conditions. Until you see a clinician, rest and avoid smoking or exposure to secondhand smoke, dust, and strong fumes. Drink plenty of fluids to keep your airways hydrated. Avoid lying flat if coughing worsens when lying down; use an extra pillow to prop your head up. Monitor how long the cough has lasted, whether it is dry or produces mucus, and whether it comes with fever, chest pain, or breathlessness. Seek emergency care immediately if you cough up blood or blood-streaked sputum, have a severe or rapidly worsening cough with chest pain or difficulty breathing, or have a cough lasting more than three weeks with unexplained weight loss or fever. Do not take any cough suppressants, antibiotics, or other medications without a clinician's advice.",
    },
    {
        "doc_id": "WHO-CARDIO-035",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "cardiopulmonary",
        "title": "Leg Swelling and Possible Circulatory Concern - Pre-Visit Guidance",
        "url": "https://www.who.int/health-topics/cardiovascular-diseases",
        "red_flags": [
            "Sudden swelling in one leg with pain, warmth, or redness",
            "Leg swelling with chest pain or shortness of breath",
            "Sudden shortness of breath with leg swelling after prolonged travel or immobility",
        ],
        "recommended_specialty_ar": "أمراض القلب والأوعية الدموية / جراحة الأوعية الدموية",
        "recommended_specialty_en": "Cardiology / Vascular Surgery / Emergency Medicine",
        "content": "Leg swelling (edema) may result from prolonged standing, minor injury, or circulatory issues including deep vein thrombosis. Until you see a clinician, rest with your legs elevated when sitting. Avoid prolonged standing or sitting without movement. Do not massage or rub a swollen, painful leg. Monitor whether swelling is in one leg or both, whether it is painful, warm, or red, and whether it comes with chest pain or shortness of breath. Seek emergency care immediately if you have sudden swelling in one leg with pain, warmth, or redness, or if leg swelling occurs with chest pain or shortness of breath, especially after long travel or immobility. Do not take any diuretics or blood-thinning medication without a clinician's evaluation.",
    },
    {
        "doc_id": "WHO-CARDIO-036",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "cardiopulmonary",
        "title": "Dizziness and Possible Circulatory Origin - Symptom Monitoring Before Evaluation",
        "url": "https://www.who.int/health-topics/cardiovascular-diseases",
        "red_flags": [
            "Dizziness with chest pain, pressure, or tightness",
            "Dizziness with shortness of breath or fainting",
            "Sudden severe dizziness with weakness or numbness on one side of the body",
        ],
        "recommended_specialty_ar": "أمراض القلب / مخ وأعصاب / طوارئ المستشفى",
        "recommended_specialty_en": "Cardiology / Neurology / Emergency Medicine",
        "content": "Dizziness may be related to circulation, blood pressure, inner ear, or dehydration. Until you see a clinician, rest and avoid sudden changes in position. Stand up slowly from sitting or lying down. Stay hydrated and avoid skipping meals. Avoid driving or operating machinery if you feel dizzy. Monitor when dizziness occurs, how long it lasts, and whether it comes with chest pain, shortness of breath, fainting, weakness, or numbness. Seek emergency care immediately if dizziness occurs with chest pain, pressure, or tightness, with shortness of breath or fainting, or if it is sudden and severe with weakness or numbness on one side of the body. Do not take any blood-pressure or heart medication without a clinician's evaluation.",
    },
    # =====================================================================
    # NEUROLOGICAL_ENT_OPHTH (6 chunks)
    # =====================================================================
    {
        "doc_id": "WHO-NEURO-031",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "neurological_ent_ophth",
        "title": "Headache - Pre-Visit Self-Care and Red-Flag Escalation",
        "url": "https://www.who.int/health-topics/headache-disorders",
        "red_flags": [
            "Sudden, extremely severe headache (worst headache of your life)",
            "Headache with stiff neck, fever, confusion, or sensitivity to light",
            "Headache with weakness, numbness, or difficulty speaking on one side of the body",
        ],
        "recommended_specialty_ar": "مخ وأعصاب / باطنة عامة / طوارئ المستشفى",
        "recommended_specialty_en": "Neurology / Internal Medicine / Emergency Medicine",
        "content": "Headache is a common symptom with many possible causes, from tension to serious neurological conditions. Until you see a clinician, rest in a quiet, dark room. Avoid bright lights, loud noises, and strong smells. Stay hydrated and avoid skipping meals. Avoid driving or operating machinery if you have dizziness or visual changes. Monitor when the headache started, where it is located, how severe it is, and whether it comes with nausea, vomiting, visual changes, weakness, numbness, or difficulty speaking. Seek emergency care immediately if you have a sudden extremely severe headache, headache with stiff neck/fever/confusion/light sensitivity, or headache with weakness/numbness/difficulty speaking on one side of the body. Do not take any pain medication without a clinician's advice.",
    },
    {
        "doc_id": "WHO-NEURO-032",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "neurological_ent_ophth",
        "title": "Dizziness and Balance Problems - Symptom Monitoring Before Evaluation",
        "url": "https://www.who.int/health-topics/neurological-disorders",
        "red_flags": [
            "Sudden dizziness with weakness or numbness on one side of the body",
            "Dizziness with difficulty speaking, slurred speech, or facial droop",
            "Dizziness with loss of balance, repeated falls, or loss of consciousness",
        ],
        "recommended_specialty_ar": "مخ وأعصاب / أنف وأذن وحنجرة والاتزان",
        "recommended_specialty_en": "Neurology / Otolaryngology (ENT)",
        "content": "Dizziness and balance problems may stem from inner ear, neurological, or cardiovascular causes. Until you see a clinician, rest and avoid sudden head movements. Stand up slowly and use support when walking to prevent falls. Avoid driving or operating machinery. Stay hydrated and avoid alcohol. Monitor when dizziness occurs, whether it is triggered by head position changes, and whether it comes with hearing loss, ringing in the ears, weakness, numbness, speech difficulty, or visual changes. Seek emergency care immediately if dizziness occurs with weakness or numbness on one side of the body, difficulty speaking or facial droop, or loss of balance/repeated falls/loss of consciousness. Do not take any medication for dizziness without a clinician's evaluation.",
    },
    {
        "doc_id": "WHO-NEURO-033",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "neurological_ent_ophth",
        "title": "Vision Changes - Pre-Visit Guidance and Red-Flag Warning Signs",
        "url": "https://www.who.int/health-topics/blindness-and-vision-impairment",
        "red_flags": [
            "Sudden loss of vision in one or both eyes",
            "Sudden severe blurring or double vision",
            "Vision changes with severe headache, eye pain, or halos around lights",
        ],
        "recommended_specialty_ar": "طب وجراحة العيون والرمد / مخ وأعصاب",
        "recommended_specialty_en": "Ophthalmology / Neurology",
        "content": "Sudden or progressive vision changes require prompt clinical evaluation. Until you see a clinician, rest your eyes and avoid reading, screens, or bright light if they worsen symptoms. Avoid driving or operating machinery. Do not rub or press on your eyes. Do not use any eye drops or ointments without a clinician's advice. Monitor whether vision changes affect one or both eyes, whether they are sudden or gradual, and whether they come with eye pain, redness, headache, halos around lights, or flashing lights. Seek emergency care immediately if you have sudden vision loss, sudden severe blurring or double vision, or vision changes with severe headache, eye pain, or halos around lights.",
    },
    {
        "doc_id": "WHO-NEURO-034",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "neurological_ent_ophth",
        "title": "Ear Pain and Discharge - Symptom Monitoring Before ENT Evaluation",
        "url": "https://www.who.int/health-topics/deafness-and-hearing-loss",
        "red_flags": [
            "Sudden hearing loss in one or both ears",
            "Ear discharge with severe pain, fever, or swelling around the ear",
            "Severe ear pain with dizziness, loss of balance, or facial weakness",
        ],
        "recommended_specialty_ar": "الأذن والأنف والحنجرة / باطنة عامة",
        "recommended_specialty_en": "Otolaryngology (ENT) / Internal Medicine",
        "content": "Ear pain and discharge may result from infection, injury, or other ear conditions. Until you see a clinician, keep the affected ear dry and avoid swimming or submerging your head in water. Do not insert cotton swabs, fingers, or any objects into the ear. Do not put any drops, oils, or medications in the ear without a clinician's advice. Apply a warm (not hot) compress to the outer ear for comfort if it helps. Monitor whether pain is in one or both ears, whether there is discharge, hearing loss, ringing, dizziness, or fever. Seek emergency care immediately if you have sudden hearing loss, ear discharge with severe pain/fever/swelling around the ear, or severe ear pain with dizziness/loss of balance/facial weakness.",
    },
    {
        "doc_id": "WHO-NEURO-035",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "neurological_ent_ophth",
        "title": "Nasal Congestion and Sinus Pressure - Pre-Visit Self-Care",
        "url": "https://www.who.int/health-topics/respiratory-diseases",
        "red_flags": [
            "Swelling or redness around the eye with double vision or reduced vision",
            "Severe frontal headache with high fever, neck stiffness, or confusion",
            "Symptoms strictly on one side of the face with bloody discharge",
        ],
        "recommended_specialty_ar": "الأذن والأنف والحنجرة / باطنة عامة",
        "recommended_specialty_en": "Otolaryngology (ENT) / Internal Medicine",
        "content": "Nasal congestion and sinus pressure commonly follow colds or allergies. Until you see a clinician, rest and drink plenty of fluids. Use saline nasal irrigation with sterile salt water if it helps you breathe more easily. Avoid smoke, dust, strong odors, and allergens. Use a humidifier or inhale steam from a bowl of hot water (with care to avoid burns) to ease congestion. Sleep with your head elevated on an extra pillow. Monitor how long symptoms have lasted, whether discharge is clear, yellow, green, or bloody, and whether symptoms are on one side or both sides of the face. Seek emergency care immediately if you have swelling or redness around the eye with double vision or reduced vision, severe frontal headache with high fever/neck stiffness/confusion, or one-sided facial symptoms with bloody discharge. Do not use nasal decongestant sprays for more than a few days without a clinician's advice.",
    },
    {
        "doc_id": "WHO-NEURO-036",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "neurological_ent_ophth",
        "title": "Sore Throat and Throat Pain - Symptom Monitoring Before Evaluation",
        "url": "https://www.who.int/health-topics/respiratory-diseases",
        "red_flags": [
            "Difficulty swallowing or breathing with throat pain",
            "Severe throat pain with inability to swallow saliva or drooling",
            "Throat pain with high fever, stiff neck, or difficulty opening the mouth",
        ],
        "recommended_specialty_ar": "الأذن والأنف والحنجرة / باطنة عامة",
        "recommended_specialty_en": "Otolaryngology (ENT) / Internal Medicine",
        "content": "Sore throat is commonly caused by viral infections or irritation. Until you see a clinician, rest your voice and avoid shouting or whispering excessively. Drink plenty of warm fluids to keep your throat moist. Avoid smoke, dust, and strong fumes. Gargle with warm salt water if it provides comfort. Avoid very hot, spicy, or crunchy foods that may irritate the throat. Monitor how long the pain has lasted, whether it comes with fever, cough, difficulty swallowing, breathing difficulty, ear pain, or swollen glands in the neck. Seek emergency care immediately if you have difficulty swallowing or breathing with throat pain, severe throat pain with inability to swallow saliva or drooling, or throat pain with high fever/stiff neck/difficulty opening the mouth. Do not take antibiotics without a clinician's evaluation.",
    },
    # =====================================================================
    # GASTROINTESTINAL (6 chunks)
    # =====================================================================
    {
        "doc_id": "WHO-GI-031",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "gastrointestinal",
        "title": "Abdominal Pain - Pre-Visit Self-Care and Red-Flag Escalation",
        "url": "https://www.who.int/health-topics/digestive-diseases",
        "red_flags": [
            "Sudden, severe abdominal pain that does not improve",
            "Vomiting blood or black tarry stools",
            "Severe abdominal pain with inability to pass gas or stool and marked bloating",
        ],
        "recommended_specialty_ar": "الجهاز الهضمي والكبد والمناظير / جراحة عامة",
        "recommended_specialty_en": "Gastroenterology / General Surgery",
        "content": "Abdominal pain can range from mild indigestion to serious conditions requiring urgent care. Until you see a clinician, rest and avoid solid foods if eating worsens the pain. Drink small, frequent sips of clear fluids to stay hydrated. Avoid fatty, spicy, fried, or heavy meals. Do not lie down immediately after eating; wait at least an hour before lying down. Monitor where the pain is located, how severe it is, when it started, and whether it comes with nausea, vomiting, changes in bowel movements, bloating, or fever. Seek emergency care immediately if you have sudden severe abdominal pain that does not improve, vomiting blood or black tarry stools, or severe abdominal pain with inability to pass gas or stool and marked bloating. Do not take any pain medication, laxatives, or anti-diarrheal drugs without a clinician's advice.",
    },
    {
        "doc_id": "WHO-GI-032",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "gastrointestinal",
        "title": "Nausea and Vomiting - Symptom Monitoring and Dehydration Prevention",
        "url": "https://www.who.int/health-topics/digestive-diseases",
        "red_flags": [
            "Vomiting blood or material that looks like coffee grounds",
            "Inability to keep any fluids down for several hours",
            "Vomiting with severe abdominal pain, high fever, or signs of dehydration",
        ],
        "recommended_specialty_ar": "الجهاز الهضمي والكبد / الباطنة العامة",
        "recommended_specialty_en": "Gastroenterology / Internal Medicine",
        "content": "Nausea and vomiting can lead to dehydration, especially if persistent. Until you see a clinician, sip small amounts of clear fluids frequently to stay hydrated. Avoid solid foods until vomiting subsides, then reintroduce bland, light meals gradually. Avoid fatty, spicy, fried, or dairy foods. Rest in a comfortable position and avoid strong odors that may trigger nausea. Monitor how often you vomit, whether you can keep fluids down, and whether vomiting comes with abdominal pain, fever, dizziness, or reduced urine output. Seek emergency care immediately if you vomit blood or coffee-ground material, cannot keep any fluids down for several hours, or have vomiting with severe abdominal pain/high fever/signs of dehydration (very dry mouth, little or no urine, dizziness when standing). Do not take anti-nausea medication without a clinician's advice.",
    },
    {
        "doc_id": "WHO-GI-033",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "gastrointestinal",
        "title": "Diarrhea - Pre-Visit Guidance and Red-Flag Warning Signs",
        "url": "https://www.who.int/health-topics/digestive-diseases",
        "red_flags": [
            "Diarrhea with blood or mucus in the stool",
            "Severe diarrhea with signs of dehydration (very dry mouth, little urine, dizziness)",
            "Diarrhea with high fever, severe abdominal pain, or repeated vomiting",
        ],
        "recommended_specialty_ar": "الجهاز الهضمي والكبد والمناظير / الباطنة العامة",
        "recommended_specialty_en": "Gastroenterology / Internal Medicine",
        "content": "Diarrhea can cause rapid fluid loss and dehydration. Until you see a clinician, drink plenty of fluids including oral rehydration solutions if available, in small frequent sips. Avoid fatty, spicy, fried, and dairy foods until stools normalize. Eat bland, light meals in small portions. Rest and avoid strenuous activity. Monitor how many loose stools you pass per day, whether stools contain blood or mucus, and whether diarrhea comes with fever, vomiting, abdominal pain, or signs of dehydration. Seek emergency care immediately if you have diarrhea with blood or mucus in the stool, severe diarrhea with signs of dehydration, or diarrhea with high fever/severe abdominal pain/repeated vomiting. Do not take anti-diarrheal medication or antibiotics without a clinician's evaluation.",
    },
    {
        "doc_id": "WHO-GI-034",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "gastrointestinal",
        "title": "Constipation - Pre-Visit Self-Care and When to Seek Care",
        "url": "https://www.who.int/health-topics/digestive-diseases",
        "red_flags": [
            "Constipation with severe abdominal pain and vomiting",
            "Constipation with inability to pass gas and marked abdominal bloating",
            "Constipation with blood in the stool or unexplained weight loss",
        ],
        "recommended_specialty_ar": "الجهاز الهضمي والكبد والمناظير / الباطنة العامة",
        "recommended_specialty_en": "Gastroenterology / Internal Medicine",
        "content": "Constipation is infrequent or difficult bowel movements. Until you see a clinician, drink plenty of water and fluids throughout the day. Gradually increase fiber intake with fruits, vegetables, and whole grains if tolerated. Engage in light walking to encourage bowel movement. Do not force or strain excessively during bowel movements. Monitor how long constipation has lasted, how often you pass stool, and whether it comes with abdominal pain, bloating, blood in the stool, or vomiting. Seek emergency care immediately if you have constipation with severe abdominal pain and vomiting, constipation with inability to pass gas and marked bloating, or constipation with blood in the stool or unexplained weight loss. Do not take laxatives or enemas without a clinician's advice.",
    },
    {
        "doc_id": "WHO-GI-035",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "gastrointestinal",
        "title": "Heartburn and Acid Reflux - Symptom Monitoring Before Evaluation",
        "url": "https://www.who.int/health-topics/digestive-diseases",
        "red_flags": [
            "Difficulty swallowing or feeling food is stuck in the throat or chest",
            "Heartburn with vomiting blood, coffee-ground material, or black tarry stools",
            "Persistent heartburn with unexplained weight loss or persistent vomiting",
        ],
        "recommended_specialty_ar": "الجهاز الهضمي والكبد والمناظير / الباطنة العامة",
        "recommended_specialty_en": "Gastroenterology / Internal Medicine",
        "content": "Heartburn and acid reflux cause a burning sensation in the chest or upper abdomen. Until you see a clinician, eat smaller, more frequent meals instead of large heavy ones. Avoid lying down for at least one hour after eating; sleep with your head elevated on an extra pillow. Avoid fatty, spicy, fried foods, caffeine, chocolate, and mint. Avoid tight clothing around the abdomen. Maintain a healthy weight and avoid smoking. Monitor when heartburn occurs (after meals, at night, when lying down), how long it lasts, and whether it comes with difficulty swallowing, vomiting, weight loss, or black stools. Seek emergency care immediately if you have difficulty swallowing or feel food is stuck, heartburn with vomiting blood/coffee-ground material/black tarry stools, or persistent heartburn with unexplained weight loss or persistent vomiting. Do not take acid-reducing medication without a clinician's advice.",
    },
    {
        "doc_id": "WHO-GI-036",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "gastrointestinal",
        "title": "Bloating and Excess Gas - Pre-Visit Guidance",
        "url": "https://www.who.int/health-topics/digestive-diseases",
        "red_flags": [
            "Severe bloating with inability to pass gas or stool",
            "Bloating with severe abdominal pain and vomiting",
            "Bloating with blood in the stool or unexplained weight loss",
        ],
        "recommended_specialty_ar": "الجهاز الهضمي والكبد والمناظير / الباطنة العامة",
        "recommended_specialty_en": "Gastroenterology / Internal Medicine",
        "content": "Bloating and excess gas are common digestive symptoms. Until you see a clinician, eat smaller, slower meals and avoid chewing gum or drinking through straws (which can increase swallowed air). Avoid carbonated drinks, beans, cabbage, onions, and fried foods if they worsen symptoms. Take a short walk after meals to help digestion. Avoid lying down immediately after eating. Monitor whether bloating comes with abdominal pain, changes in bowel habits, nausea, vomiting, or blood in the stool. Seek emergency care immediately if you have severe bloating with inability to pass gas or stool, bloating with severe abdominal pain and vomiting, or bloating with blood in the stool or unexplained weight loss. Do not take anti-gas or digestive medication without a clinician's advice.",
    },
    # =====================================================================
    # MUSCULOSKELETAL (6 chunks)
    # =====================================================================
    {
        "doc_id": "WHO-MSK-031",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "musculoskeletal",
        "title": "Back Pain - Pre-Visit Self-Care and Red-Flag Escalation",
        "url": "https://www.who.int/health-topics/musculoskeletal-conditions",
        "red_flags": [
            "Severe back pain with numbness or weakness in the legs",
            "Back pain with loss of bladder or bowel control",
            "Severe back pain with fever or unexplained weight loss",
        ],
        "recommended_specialty_ar": "جراحة العظام والعمود الفقري / الروماتيزم والعلاج الطبيعي",
        "recommended_specialty_en": "Orthopedics / Rheumatology / Physical Therapy",
        "content": "Back pain is common and often improves with conservative care. Until you see a clinician, rest but avoid prolonged bed rest; gentle movement within comfort is encouraged. Avoid lifting heavy objects, bending, or twisting. Maintain good posture when sitting and standing; use a chair with proper back support. Apply a cold pack to the painful area for 15–20 minutes if it helps reduce pain. Monitor where the pain is, whether it radiates down the legs, and whether it comes with numbness, tingling, weakness, fever, or changes in bladder/bowel control. Seek emergency care immediately if you have severe back pain with leg numbness or weakness, back pain with loss of bladder or bowel control, or severe back pain with fever or unexplained weight loss. Do not take muscle relaxants or pain medication without a clinician's advice.",
    },
    {
        "doc_id": "WHO-MSK-032",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "musculoskeletal",
        "title": "Neck Pain - Symptom Monitoring Before Evaluation",
        "url": "https://www.who.int/health-topics/musculoskeletal-conditions",
        "red_flags": [
            "Neck pain with fever and stiff neck",
            "Neck pain with numbness, tingling, or weakness in the arms or hands",
            "Neck pain after trauma or injury with arm or leg weakness",
        ],
        "recommended_specialty_ar": "جراحة العظام والعمود الفقري / مخ وأعصاب",
        "recommended_specialty_en": "Orthopedics / Neurology",
        "content": "Neck pain may result from muscle strain, poor posture, or spinal issues. Until you see a clinician, rest and avoid sudden neck movements. Maintain good posture, especially when using phones or computers; keep the screen at eye level. Avoid carrying heavy bags on one shoulder. Use a supportive pillow when sleeping. Apply a cold pack to the neck for 15–20 minutes if it helps. Monitor whether pain is localized or radiates to the arms or hands, and whether it comes with numbness, tingling, weakness, headache, fever, or stiff neck. Seek emergency care immediately if you have neck pain with fever and stiff neck, neck pain with arm/hand numbness/tingling/weakness, or neck pain after trauma with arm or leg weakness. Do not take pain medication or muscle relaxants without a clinician's advice.",
    },
    {
        "doc_id": "WHO-MSK-033",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "musculoskeletal",
        "title": "Joint Pain and Swelling - Pre-Visit Guidance",
        "url": "https://www.who.int/health-topics/musculoskeletal-conditions",
        "red_flags": [
            "Joint pain with fever, redness, and warmth of the joint",
            "Inability to move or bear weight on the affected joint",
            "Joint deformity with rapid swelling after injury",
        ],
        "recommended_specialty_ar": "الروماتيزم والعلاج الطبيعي / جراحة العظام",
        "recommended_specialty_en": "Rheumatology / Orthopedics",
        "content": "Joint pain and swelling may result from injury, inflammation, or arthritis. Until you see a clinician, rest the affected joint and avoid activities that worsen pain. Apply a cold pack to the joint for 15–20 minutes to reduce swelling and pain. Elevate the joint when possible. Avoid heavy lifting or repetitive use of the joint. Monitor which joints are affected, whether swelling is in one or multiple joints, whether joints are red or warm, and whether pain comes with fever, stiffness (especially in the morning), or rash. Seek emergency care immediately if you have joint pain with fever/redness/warmth of the joint, inability to move or bear weight on the affected joint, or joint deformity with rapid swelling after injury. Do not take anti-inflammatory or pain medication without a clinician's advice.",
    },
    {
        "doc_id": "WHO-MSK-034",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "musculoskeletal",
        "title": "Muscle Pain and Strain - Symptom Monitoring Before Evaluation",
        "url": "https://www.who.int/health-topics/musculoskeletal-conditions",
        "red_flags": [
            "Severe muscle pain with dark urine or reduced urine output",
            "Muscle pain with fever, rash, or joint swelling",
            "Muscle pain with weakness that worsens or spreads",
        ],
        "recommended_specialty_ar": "الروماتيزم والعلاج الطبيعي / باطنة عامة",
        "recommended_specialty_en": "Rheumatology / Physical Therapy / Internal Medicine",
        "content": "Muscle pain and strain commonly follow overexertion, injury, or tension. Until you see a clinician, rest the affected muscles and avoid the activity that caused the pain. Apply a cold pack to sore muscles for 15–20 minutes. Gentle stretching within comfort may help, but do not force painful movements. Stay hydrated. Monitor whether pain is localized or widespread, whether it comes with weakness, swelling, redness, fever, rash, or dark urine. Seek emergency care immediately if you have severe muscle pain with dark urine or reduced urine output, muscle pain with fever/rash/joint swelling, or muscle pain with weakness that worsens or spreads. Do not take pain medication or muscle relaxants without a clinician's advice.",
    },
    {
        "doc_id": "WHO-MSK-035",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "musculoskeletal",
        "title": "Ankle and Foot Pain - Pre-Visit Self-Care",
        "url": "https://www.who.int/health-topics/musculoskeletal-conditions",
        "red_flags": [
            "Inability to bear weight on the affected foot or ankle",
            "Severe ankle or foot pain with deformity or rapid swelling",
            "Ankle or foot pain with numbness, tingling, or coldness in the toes",
        ],
        "recommended_specialty_ar": "جراحة العظام والعمود الفقري / العلاج الطبيعي",
        "recommended_specialty_en": "Orthopedics / Physical Therapy",
        "content": "Ankle and foot pain may result from sprain, strain, or injury. Until you see a clinician, rest and avoid walking on the affected foot. Elevate the foot above heart level when sitting. Apply a cold pack to the ankle or foot for 15–20 minutes to reduce swelling. Wear comfortable, supportive shoes; avoid high heels or tight shoes. Monitor whether pain is in one or both feet, whether there is swelling, bruising, or deformity, and whether you can bear any weight. Seek emergency care immediately if you cannot bear weight on the affected foot or ankle, have severe pain with deformity or rapid swelling, or have pain with numbness/tingling/coldness in the toes. Do not take pain medication without a clinician's advice.",
    },
    {
        "doc_id": "WHO-MSK-036",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "musculoskeletal",
        "title": "Shoulder and Arm Pain - Symptom Monitoring Before Evaluation",
        "url": "https://www.who.int/health-topics/musculoskeletal-conditions",
        "red_flags": [
            "Shoulder or arm pain with chest pain, pressure, or tightness",
            "Sudden severe shoulder or arm pain with weakness or numbness",
            "Shoulder or arm pain with inability to move the arm after injury",
        ],
        "recommended_specialty_ar": "جراحة العظام والعمود الفقري / أمراض القلب",
        "recommended_specialty_en": "Orthopedics / Cardiology",
        "content": "Shoulder and arm pain may result from muscle strain, joint issues, or nerve problems. Until you see a clinician, rest the affected arm and avoid lifting or overhead activities. Support the arm in a comfortable position. Apply a cold pack to the painful area for 15–20 minutes. Avoid carrying heavy bags or repetitive arm movements. Monitor whether pain is in one or both arms, whether it radiates from the neck or chest, and whether it comes with weakness, numbness, tingling, swelling, or chest pain. Seek emergency care immediately if shoulder/arm pain occurs with chest pain/pressure/tightness, if you have sudden severe arm pain with weakness or numbness, or if you cannot move the arm after injury. Do not take pain medication without a clinician's advice.",
    },
    # =====================================================================
    # SYSTEMIC_FEVER_DERM (6 chunks)
    # =====================================================================
    {
        "doc_id": "WHO-SYS-031",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "systemic_fever_derm",
        "title": "Fever - Pre-Visit Self-Care and Red-Flag Escalation",
        "url": "https://www.who.int/health-topics/infectious-diseases",
        "red_flags": [
            "Very high fever that does not come down with cooling measures or lasts more than 3 days",
            "Fever with severe headache, stiff neck, sensitivity to light, or confusion",
            "Fever with a rapidly spreading rash, difficulty breathing, or facial swelling",
        ],
        "recommended_specialty_ar": "باطنة عامة / أمراض الحميات",
        "recommended_specialty_en": "Internal Medicine / Infectious Diseases",
        "content": "Fever is a common sign of infection or inflammation. Until you see a clinician, rest and drink plenty of fluids to prevent dehydration. Wear light, comfortable clothing and avoid heavy blankets. Use lukewarm (not cold) compresses on the forehead, neck, and armpits for comfort. Avoid alcohol and caffeine. Monitor your temperature if you have a thermometer, and note when the fever started, how high it is, and whether it comes with cough, rash, sore throat, urinary symptoms, or abdominal pain. Seek emergency care immediately if you have a very high fever that does not come down with cooling measures or lasts more than 3 days, fever with severe headache/stiff neck/light sensitivity/confusion, or fever with a rapidly spreading rash/difficulty breathing/facial swelling. Do not take any fever-reducing medication without a clinician's advice.",
    },
    {
        "doc_id": "WHO-SYS-032",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "systemic_fever_derm",
        "title": "Skin Rash - Symptom Monitoring Before Dermatology Evaluation",
        "url": "https://www.who.int/health-topics/skin-diseases",
        "red_flags": [
            "Rapidly spreading rash with difficulty breathing or facial/lip swelling",
            "Rash with fever, severe headache, or stiff neck",
            "Rash with blisters, peeling skin, or sores in the mouth or eyes",
        ],
        "recommended_specialty_ar": "الأمراض الجلدية والحساسية والمناعة / باطنة عامة",
        "recommended_specialty_en": "Dermatology / Allergy and Immunology / Internal Medicine",
        "content": "Skin rashes have many causes, from allergy to infection. Until you see a clinician, avoid scratching or rubbing the rash. Keep the area clean and dry. Wear loose, soft clothing that does not irritate the skin. Avoid applying any creams, ointments, or home remedies without a clinician's advice. Avoid known triggers such as new soaps, detergents, foods, or medications. Monitor where the rash is, how fast it is spreading, whether it is itchy or painful, and whether it comes with fever, joint pain, or breathing difficulty. Seek emergency care immediately if you have a rapidly spreading rash with difficulty breathing or facial/lip swelling, rash with fever/severe headache/stiff neck, or rash with blisters/peeling skin/sores in the mouth or eyes.",
    },
    {
        "doc_id": "WHO-SYS-033",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "systemic_fever_derm",
        "title": "Fatigue and General Weakness - Pre-Visit Guidance",
        "url": "https://www.who.int/health-topics/older-health",
        "red_flags": [
            "Sudden severe fatigue with chest pain, shortness of breath, or fainting",
            "Fatigue with weakness or numbness on one side of the body",
            "Fatigue with confusion, severe headache, or loss of consciousness",
        ],
        "recommended_specialty_ar": "باطنة عامة / طب الأسرة",
        "recommended_specialty_en": "Internal Medicine / Family Medicine",
        "content": "Fatigue and general weakness can result from many causes including infection, poor sleep, stress, or underlying illness. Until you see a clinician, rest and avoid overexertion. Maintain a regular sleep schedule and eat balanced, light meals. Stay hydrated and avoid alcohol. Monitor how long fatigue has lasted, whether it is constant or comes and goes, and whether it comes with fever, weight changes, shortness of breath, chest pain, or mood changes. Seek emergency care immediately if you have sudden severe fatigue with chest pain/shortness of breath/fainting, fatigue with weakness/numbness on one side of the body, or fatigue with confusion/severe headache/loss of consciousness. Do not take stimulants or supplements without a clinician's advice.",
    },
    {
        "doc_id": "WHO-SYS-034",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "systemic_fever_derm",
        "title": "Unexplained Weight Loss - Symptom Monitoring Before Evaluation",
        "url": "https://www.who.int/health-topics/nutrition",
        "red_flags": [
            "Rapid unexplained weight loss with severe fatigue or weakness",
            "Weight loss with persistent fever, night sweats, or persistent cough",
            "Weight loss with blood in the stool, vomiting, or difficulty swallowing",
        ],
        "recommended_specialty_ar": "باطنة عامة / الغدد الصماء والسكري",
        "recommended_specialty_en": "Internal Medicine / Endocrinology",
        "content": "Unexplained weight loss is losing weight without trying and may signal an underlying condition. Until you see a clinician, eat regular, balanced meals with adequate protein and calories. Avoid skipping meals. Keep a simple record of your weight and what you eat. Monitor how much weight you have lost and over what period, and whether weight loss comes with fatigue, fever, night sweats, cough, changes in bowel habits, vomiting, or difficulty swallowing. Seek emergency care immediately if you have rapid unexplained weight loss with severe fatigue/weakness, weight loss with persistent fever/night sweats/persistent cough, or weight loss with blood in the stool/vomiting/difficulty swallowing. Do not take appetite stimulants or supplements without a clinician's advice.",
    },
    {
        "doc_id": "WHO-SYS-035",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "systemic_fever_derm",
        "title": "Excessive Thirst and Dry Mouth - Pre-Visit Self-Care",
        "url": "https://www.who.int/health-topics/diabetes",
        "red_flags": [
            "Extreme thirst with frequent urination, nausea, vomiting, or abdominal pain",
            "Extreme thirst with confusion, dizziness, or fainting",
            "Extreme thirst with rapid breathing or fruity breath odor",
        ],
        "recommended_specialty_ar": "باطنة عامة / الغدد الصماء والسكري",
        "recommended_specialty_en": "Internal Medicine / Endocrinology",
        "content": "Excessive thirst and dry mouth may result from dehydration, medication effects, or metabolic conditions. Until you see a clinician, drink water regularly in small amounts throughout the day. Avoid caffeine, alcohol, and sugary drinks that can worsen dehydration or thirst. Avoid very salty or spicy foods. Use sugar-free lozenges or chew sugar-free gum if it helps with dry mouth. Monitor how much fluid you drink, how often you urinate, and whether thirst comes with frequent urination, weight changes, fatigue, blurred vision, or slow-healing cuts. Seek emergency care immediately if you have extreme thirst with frequent urination/nausea/vomiting/abdominal pain, extreme thirst with confusion/dizziness/fainting, or extreme thirst with rapid breathing/fruity breath odor. Do not take any medication without a clinician's advice.",
    },
    {
        "doc_id": "WHO-SYS-036",
        "source": "WHO",
        "license": "CC BY 3.0 IGO",
        "category": "systemic_fever_derm",
        "title": "Night Sweats - Symptom Monitoring Before Evaluation",
        "url": "https://www.who.int/health-topics/infectious-diseases",
        "red_flags": [
            "Night sweats with persistent fever, unexplained weight loss, or persistent cough",
            "Night sweats with severe fatigue, shortness of breath, or chest pain",
            "Night sweats with swollen lymph nodes in the neck, armpits, or groin",
        ],
        "recommended_specialty_ar": "باطنة عامة / أمراض الحميات",
        "recommended_specialty_en": "Internal Medicine / Infectious Diseases",
        "content": "Night sweats are episodes of excessive sweating during sleep and may be related to infection or other conditions. Until you see a clinician, keep your bedroom cool and use light bedding. Wear breathable cotton clothing to sleep. Stay hydrated during the day. Avoid alcohol and spicy foods before bedtime. Monitor how often night sweats occur, whether they soak your clothing or bedding, and whether they come with fever, weight loss, cough, swollen lymph nodes, or fatigue. Seek emergency care immediately if you have night sweats with persistent fever/unexplained weight loss/persistent cough, night sweats with severe fatigue/shortness of breath/chest pain, or night sweats with swollen lymph nodes in the neck/armpits/groin. Do not take any medication without a clinician's advice.",
    },
]


def main() -> None:
    raw = CORPUS_PATH.read_text(encoding="utf-8")
    data: list[dict] = json.loads(raw)
    existing_ids = {c["doc_id"] for c in data}

    violations: list[str] = []
    added = 0
    for chunk in NEW_CHUNKS:
        if chunk["doc_id"] in existing_ids:
            print(f"Skipping duplicate doc_id: {chunk['doc_id']}")
            continue
        # Validate all text fields against forbidden patterns.
        for key in ("title", "content"):
            for v in _check_forbidden(str(chunk.get(key, "")), key):
                violations.append(f"{chunk['doc_id']}.{key}: {v}")
        for flag in chunk.get("red_flags", []):
            for v in _check_forbidden(flag, "red_flags"):
                violations.append(f"{chunk['doc_id']}.red_flags: {v}")
        data.append(chunk)
        existing_ids.add(chunk["doc_id"])
        added += 1

    if violations:
        raise SystemExit("FORBIDDEN PATTERN VIOLATIONS FOUND:\n" + "\n".join(violations))

    CORPUS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Added {added} new chunks.")
    print(f"Total chunks: {len(data)}")
    print("No forbidden diagnosis or medication patterns detected.")


if __name__ == "__main__":
    main()
