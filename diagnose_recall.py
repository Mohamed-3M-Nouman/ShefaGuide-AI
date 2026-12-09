import json
import sys

sys.path.insert(0, "C:/Users/serag/Desktop/ShefaGuide-AI")
from app.rag.dialect_normalizer import get_dialect_normalizer
from app.safety.pii_scrubber import scrub_pii

normalizer = get_dialect_normalizer()
cases = json.loads(
    open("C:/Users/serag/Desktop/ShefaGuide-AI/eval/labeled_cases.json", encoding="utf-8").read()
)

out = []
for case_id in ["EVAL-011", "EVAL-012", "EVAL-035", "EVAL-059", "EVAL-060"]:
    case = next(c for c in cases if c["case_id"] == case_id)
    scrubbed = scrub_pii(case["user_input"])
    result = normalizer.normalize(scrubbed)
    out.append(case_id + ": linked=" + str(result.linked_doc_ids))
    out.append("  expected=" + str(case["expected_doc_ids"]))
    out.append("  active=" + str([m.slang_id for m in result.active_matches]))
    out.append("")

open("C:/Users/serag/Desktop/ShefaGuide-AI/diagnose_recall_out.txt", "w", encoding="utf-8").write(
    "\n".join(out)
)
print("Done, wrote diagnose_recall_out.txt")
