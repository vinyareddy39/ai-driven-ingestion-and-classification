"""Holistic Document Classifier combining Trained ML and Taxonomy Signals.

Combines trained TF-IDF + LogisticRegression model with text structural signals,
keywords, and extracted field concepts. Eliminates 'unknown' by always providing
the best guess with calibrated confidence, the second-best guess, and routing to review
if unsure, with 'General document' as the neutral fallback.
"""

import math
import re
from typing import Any, Dict, List, Optional, Tuple
from app.adapters.classifier import get_classifier
from app.core.config_loader import ConfigLoader


DISPLAY_NAMES = {
    "invoice": "Invoice",
    "receipt": "Receipt",
    "contract": "Contract / Agreement",
    "letter": "Email / Message / Letter",
    "meeting_notes": "Meeting Notes",
    "memo": "Memo",
    "form": "Form",
    "id_document": "ID Document",
    "bank_statement": "Bank Statement",
    "report": "Report",
    "resume": "Resume / CV",
    "medical_report": "Medical Report",
    "purchase_order": "Purchase Order",
    "utility_bill": "Utility Bill",
    "general_document": "General document",
}


def infer_general_document_type(full_text: str, fields: List[Dict[str, Any]]) -> Tuple[str, str]:
    """Fallback structural analysis when ML model is inconclusive."""
    tl = full_text.lower()

    if any(k in tl for k in ["meeting notes", "attendees:", "action items", "discussion points", "meeting minutes"]):
        return "Meeting Notes", "Document contains meeting agenda, attendees, or action items."
    if any(k in tl for k in ["memorandum", "internal memo", "memo to:", "notice to all"]):
        return "Memo", "Document contains formal internal memorandum header."
    if any(k in tl for k in ["dear ", "sincerely", "best regards", "yours faithfully", "to whom it may concern"]) or (
        "subject:" in tl and ("from:" in tl or "to:" in tl)
    ):
        return "Email / Message / Letter", "Document structured as email, message, or letter correspondence."
    if any(k in tl for k in ["resume", "curriculum vitae", "work experience", "education", "employment history"]):
        return "Resume / CV", "Document structured as personal curriculum vitae with employment history."
    if any(k in tl for k in ["bank statement", "account statement", "opening balance", "closing balance"]):
        return "Bank Statement", "Document contains financial account transaction summary and ledger balance."
    if any(k in tl for k in ["utility bill", "electric bill", "electricity", "water bill", "gas bill", "units consumed", "consumer number", "meter reading", "kwh", "service address"]):
        return "Utility Bill", "Document contains utility service consumption, meter details, and periodic billing."
    if any(k in tl for k in ["receipt", "total paid", "payment received", "cash", "merchant", "store receipt"]):
        return "Receipt", "Proof of purchase or payment acknowledgment."
    if any(k in tl for k in ["purchase order", "po number", "po ref", "order date", "vendor", "ship to", "purchase requisition"]):
        return "Purchase Order", "Commercial purchase requisition with itemized vendor order."
    if any(k in tl for k in ["passport", "identity card", "national id", "driver license", "driving license", "date of birth", "aadhaar", "pan card"]):
        return "ID Document", "Document contains identity credential details and date of birth."
    if any(k in tl for k in ["patient", "diagnosis", "physician", "prescription", "vital signs", "hospital"]):
        return "Medical Report", "Document contains patient diagnosis, physician details, or clinical findings."
    if any(k in tl for k in ["application form", "registration form", "intake form", "applicant signature"]):
        return "Form", "Document structured as form with input fields and applicant declaration."
    if any(k in tl for k in ["agreement", "parties", "hereby agree", "contract", "terms and conditions", "disclosing party"]):
        return "Contract / Agreement", "Legally binding agreement with terms and signatory blocks."
    if any(k in tl for k in ["invoice", "invoice no", "bill to", "due date", "amount due", "remit to"]):
        return "Invoice", "Commercial billing document requesting payment."

    pair_count = sum(1 for f in fields if f.get("structure_type") in ["pair", "label_value_pair"] or bool(f.get("label")))
    list_count = sum(1 for f in fields if f.get("structure_type") in ["list", "list_item", "list_pair"])
    sec_count = sum(1 for f in fields if f.get("structure_type") in ["heading", "section_heading"])

    explanation = f"General document with {sec_count} sections, {list_count} list items, and {pair_count} structured fields."
    return "General document", explanation


class GeneralizedDocumentClassifier:
    """Hybrid Classifier combining Trained ML and Taxonomy Evidence."""

    def __init__(self, config_loader: Optional[ConfigLoader] = None):
        self.loader = config_loader or ConfigLoader.get_instance()
        self.ml_classifier = get_classifier()

    def classify(
        self,
        full_text: str,
        fields: List[Dict[str, Any]],
        table_rows: List[Any],
        has_dates: bool = False,
        has_title_block: bool = False,
    ) -> Dict[str, Any]:
        """Classify document combining trained ML model with rule-based text evidence."""
        taxonomy = self.loader.taxonomy
        metadata = self.loader.taxonomy_metadata

        min_conf = float(metadata.get("minimum_confidence", 0.45))
        ambiguity_margin = float(metadata.get("ambiguity_margin", 0.12))

        if not full_text or len(full_text.strip().split()) < 3:
            gen_type, gen_reason = infer_general_document_type(full_text or "", fields or [])
            return {
                "type": gen_type,
                "type_confidence": 0.50,
                "top_candidates": [{"type": gen_type, "score": 0.50}],
                "top_candidate": gen_type,
                "second_candidate": None,
                "scores": {gen_type: 0.50},
                "needs_review": False,
                "review_reasons": [],
                "reason": gen_reason,
                "type_explanation": gen_reason,
            }

        text_lower = full_text.lower()
        extracted_labels = [f.get("label", "").lower().strip() for f in fields if f.get("label")]

        # -------------------------------------------------------------------
        # 1. ML Model Inference
        # -------------------------------------------------------------------
        try:
            ml_result = self.ml_classifier.predict(full_text)
            ml_probs = ml_result.probabilities or {}
        except Exception:
            ml_probs = {}

        # -------------------------------------------------------------------
        # 2. Linguistic & Structural Taxonomy Scoring
        # -------------------------------------------------------------------
        tax_scores: Dict[str, float] = {}
        for class_name, class_def in taxonomy.items():
            if class_name in ("unknown",):
                continue
            score = 0.0

            # Linguistic keywords
            keywords = class_def.get("keywords", [])
            kw_hits = 0
            for kw in keywords:
                kw_str = kw.lower().strip()
                if kw_str in text_lower:
                    kw_hits += 1
                    # Give extra weight if exact phrase match
                    score += 1.5 + (0.5 if f" {kw_str} " in f" {text_lower} " else 0.0)

            if keywords:
                score += (kw_hits / len(keywords)) * 4.0

            # Negative keywords
            negative_keywords = class_def.get("negative_keywords", [])
            for n_kw in negative_keywords:
                if n_kw.lower().strip() in text_lower:
                    score -= 10.0
                    break

            # Extracted field concepts
            field_concepts = class_def.get("field_concepts", [])
            for concept in field_concepts:
                c_clean = concept.replace("_", " ").lower()
                for el in extracted_labels:
                    if c_clean in el or el in c_clean:
                        score += 2.5
                        break

            # Structural cues
            structural = class_def.get("structural_cues", {})
            if structural.get("has_line_items") and len(table_rows) > 0:
                score += 2.0
            if structural.get("has_totals_summary") and any(w in text_lower for w in ["total", "subtotal", "balance due", "amount due"]):
                score += 2.0
            if structural.get("has_signature_block") and any(w in text_lower for w in ["signature", "signed", "in witness whereof"]):
                score += 2.5
            if structural.get("has_transaction_table") and len(table_rows) > 0:
                score += 2.5
            if structural.get("has_attendees_list") and "attendees" in text_lower:
                score += 3.0
            if structural.get("has_action_items") and "action item" in text_lower:
                score += 3.0
            if structural.get("has_memo_header") and any(w in text_lower for w in ["memo to:", "memo from:", "memorandum"]):
                score += 3.0
            if structural.get("has_salutation") and any(w in text_lower for w in ["dear ", "to whom it may concern"]):
                score += 3.0
            if structural.get("has_signoff") and any(w in text_lower for w in ["sincerely", "best regards", "regards", "yours truly", "yours faithfully"]):
                score += 3.0
            if structural.get("has_personal_info_grid") and any(w in text_lower for w in ["date of birth", "nationality", "id number"]):
                score += 3.0
            if structural.get("has_chronology") and any(w in text_lower for w in ["experience", "education", "skills"]):
                score += 3.0
            if structural.get("has_clinical_sections") and any(w in text_lower for w in ["diagnosis", "physician", "patient"]):
                score += 3.0
            if structural.get("has_usage_metrics") and any(w in text_lower for w in ["meter reading", "kwh", "units consumed", "service address", "consumer number"]):
                score += 3.5
            if structural.get("has_service_period") and any(w in text_lower for w in ["billing period", "current charges", "bill date"]):
                score += 2.5

            # Prevent forcing into invoice when specific specialized document cues are present
            if class_name == "invoice":
                if any(k in text_lower for k in ["utility bill", "electric bill", "electricity", "water bill", "gas bill", "units consumed", "consumer number"]):
                    score -= 8.0
                elif any(k in text_lower for k in ["purchase order", "po number", "purchase requisition", "po ref"]):
                    score -= 8.0
                elif any(k in text_lower for k in ["bank statement", "account statement", "opening balance", "closing balance"]):
                    score -= 8.0
                elif any(k in text_lower for k in ["store receipt", "receipt no", "cash receipt", "auth code"]):
                    score -= 5.0
                elif any(k in text_lower for k in ["passport", "identity card", "national id", "driving license"]):
                    score -= 8.0
                elif any(k in text_lower for k in ["meeting notes", "meeting minutes", "attendees"]):
                    score -= 8.0

            tax_scores[class_name] = max(0.01, score)

        # Normalize taxonomy scores with softmax (T=1.8 for balanced sharpness)
        T = 1.8
        exp_tax = {k: math.exp(v / T) for k, v in tax_scores.items()}
        sum_exp_tax = sum(exp_tax.values())
        norm_tax_probs = {k: float(v / sum_exp_tax) for k, v in exp_tax.items()}

        # -------------------------------------------------------------------
        # 3. Hybrid Ensemble Combination (ML + Taxonomy)
        # -------------------------------------------------------------------
        all_candidate_keys = set(norm_tax_probs.keys()).union(ml_probs.keys())
        all_candidate_keys.discard("unknown")

        hybrid_scores: Dict[str, float] = {}
        for c in all_candidate_keys:
            p_ml = ml_probs.get(c, 0.0)
            p_tax = norm_tax_probs.get(c, 0.0)
            # Weighted average: 50% ML model, 50% rule/vocabulary evidence
            comb = (0.50 * p_ml) + (0.50 * p_tax)
            hybrid_scores[c] = comb

        # Normalize hybrid distribution
        sum_h = sum(hybrid_scores.values()) or 1.0
        hybrid_probs = {k: float(v / sum_h) for k, v in hybrid_scores.items()}

        # Sort classes descending
        sorted_classes = sorted(hybrid_probs.items(), key=lambda x: x[1], reverse=True)
        top_slug, top_score = sorted_classes[0]
        second_slug, second_score = sorted_classes[1] if len(sorted_classes) > 1 else ("", 0.0)

        # Map to display titles
        def get_display_name(slug: str) -> str:
            if slug in DISPLAY_NAMES:
                return DISPLAY_NAMES[slug]
            if slug in taxonomy:
                return taxonomy[slug].get("title", slug.replace("_", " ").title())
            return slug.replace("_", " ").title()

        top_display = get_display_name(top_slug)
        second_display = get_display_name(second_slug) if second_slug else ""

        top_candidates = [
            {"type": get_display_name(k), "slug": k, "score": round(v, 4)}
            for k, v in sorted_classes[:4]
        ]

        # -------------------------------------------------------------------
        # 4. Uncertainty & Review Routing Evaluation (NEVER Output 'unknown')
        # -------------------------------------------------------------------
        needs_review = False
        review_reasons = []

        # If top score is very weak or flat across all categories -> fallback to General document
        if top_score < 0.28:
            gen_type, gen_reason = infer_general_document_type(full_text, fields)
            final_type = gen_type
            final_conf = max(top_score, 0.45)
            explanation = gen_reason
            needs_review = True
            review_reasons.append(f"Document does not strongly match specific taxonomy (confidence {top_score:.2f}); classified as '{final_type}'.")
        else:
            final_type = top_display
            final_conf = top_score
            explanation = f"Classified as {top_display} with {top_score*100:.1f}% confidence."

            # Review triggers:
            # 1. Confidence below acceptance threshold
            if top_score < min_conf:
                needs_review = True
                review_reasons.append(
                    f"Confidence ({top_score:.2f}) for '{top_display}' is below auto-accept threshold ({min_conf:.2f})."
                )

            # 2. Ambiguity: two candidates are very close
            if (top_score - second_score) < ambiguity_margin:
                needs_review = True
                review_reasons.append(
                    f"Ambiguity margin ({top_score - second_score:.2f}) between top candidates '{top_display}' ({top_score:.2f}) and '{second_display}' ({second_score:.2f}) is close."
                )

        return {
            "type": final_type,
            "type_slug": top_slug,
            "type_confidence": round(final_conf, 4),
            "top_candidates": top_candidates,
            "top_candidate": top_display,
            "second_candidate": second_display or None,
            "best_guess": {"type": top_display, "slug": top_slug, "score": round(top_score, 4)},
            "second_guess": {"type": second_display, "slug": second_slug, "score": round(second_score, 4)} if second_display else None,
            "scores": {get_display_name(k): round(v, 4) for k, v in sorted_classes},
            "raw_scores": {k: round(v, 4) for k, v in sorted_classes},
            "needs_review": needs_review,
            "review_reasons": review_reasons,
            "reason": explanation,
            "type_explanation": explanation,
        }
