"""Document Classifier Adapter implementing Classifier interface using scikit-learn."""

import os
from pathlib import Path
from typing import Dict, List, Optional
import joblib
import numpy as np
from app.core.interfaces import ClassificationResult, Classifier
from app.core.config import get_app_settings

ALL_CLASSES = [
    "invoice",
    "receipt",
    "contract",
    "letter",
    "meeting_notes",
    "memo",
    "form",
    "id_document",
    "bank_statement",
    "report",
    "resume",
    "medical_report",
    "purchase_order",
    "utility_bill",
    "general_document",
]


class SklearnDocumentClassifier(Classifier):
    """Scikit-Learn TF-IDF + Logistic Regression document classifier."""

    def __init__(
        self,
        model_path: Optional[str] = None,
        model_name: str = "tfidf_logistic_regression",
        model_version: str = "v2.5.0",
    ):
        self.model_name = model_name
        self.model_version = model_version
        self.pipeline = None
        self.classes_ = ALL_CLASSES
        self.model_path = model_path
        if model_path and os.path.exists(model_path):
            self.load(model_path)

    def load(self, path: str) -> None:
        """Load trained model pipeline and metadata from joblib."""
        data = joblib.load(path)
        if isinstance(data, dict):
            self.pipeline = data.get("pipeline")
            self.model_name = data.get("model_name", self.model_name)
            self.model_version = data.get("model_version", self.model_version)
            self.classes_ = data.get("classes", ALL_CLASSES)
        else:
            self.pipeline = data
        self.model_path = path

    def save(self, path: str, extra_meta: Optional[Dict] = None) -> None:
        """Save model pipeline and version metadata."""
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        payload = {
            "pipeline": self.pipeline,
            "model_name": self.model_name,
            "model_version": self.model_version,
            "classes": self.classes_,
            "metadata": extra_meta or {},
        }
        joblib.dump(payload, path)
        self.model_path = path

    # -----------------------------------------------------------------------
    # Fallback heuristic prediction when no trained model is saved yet
    # -----------------------------------------------------------------------
    def _heuristic_predict(self, text: str) -> ClassificationResult:
        text_lower = text.lower()
        scores = {c: 0.05 for c in ALL_CLASSES}

        if any(w in text_lower for w in ["invoice", "total amount", "due date", "bill to", "subtotal"]):
            scores["invoice"] += 0.85
        if any(w in text_lower for w in ["receipt", "total paid", "payment received", "cash", "merchant", "pos terminal"]):
            scores["receipt"] += 0.88
        if any(w in text_lower for w in ["agreement", "parties", "hereby agree", "contract", "confidentiality"]):
            scores["contract"] += 0.85
        if any(w in text_lower for w in ["dear", "sincerely", "regards", "yours faithfully", "best regards"]):
            scores["letter"] += 0.80
        if any(w in text_lower for w in ["meeting notes", "meeting minutes", "attendees", "action items", "agenda"]):
            scores["meeting_notes"] += 0.90
        if any(w in text_lower for w in ["memorandum", "memo to:", "memo from:", "internal memo", "interoffice memo"]):
            scores["memo"] += 0.90
        if any(w in text_lower for w in ["application form", "registration form", "intake form", "applicant signature"]):
            scores["form"] += 0.85
        if any(w in text_lower for w in ["passport", "identity card", "national id", "driver license", "driving license", "date of birth"]):
            scores["id_document"] += 0.92
        if any(w in text_lower for w in ["bank statement", "account number", "opening balance", "closing balance", "ledger balance"]):
            scores["bank_statement"] += 0.88
        if any(w in text_lower for w in ["report", "executive summary", "quarterly report", "audit report", "findings and recommendations"]):
            scores["report"] += 0.85
        if any(w in text_lower for w in ["resume", "curriculum vitae", "work experience", "education", "technical skills"]):
            scores["resume"] += 0.92
        if any(w in text_lower for w in ["medical report", "patient id", "diagnosis", "physician", "prescription", "vital signs"]):
            scores["medical_report"] += 0.88
        if any(w in text_lower for w in ["purchase order", "po number", "vendor", "requisition", "ship to"]):
            scores["purchase_order"] += 0.85
        if any(w in text_lower for w in ["utility bill", "electric bill", "electricity", "water bill", "gas bill", "units consumed", "consumer number", "meter reading", "kwh", "service address"]):
            scores["utility_bill"] += 0.90

        # Normalize to probability distribution
        total = sum(scores.values())
        probs = {k: float(v / total) for k, v in scores.items()}
        best_class = max(probs, key=probs.get)
        best_conf = probs[best_class]

        # Never return unknown - fallback to general_document if no specific class matches
        if best_conf < 0.25 or len(text.strip().split()) < 4:
            best_class = "general_document"
            best_conf = max(best_conf, 0.40)

        return ClassificationResult(
            predicted_class=best_class,
            confidence=round(best_conf, 4),
            probabilities={k: round(v, 4) for k, v in probs.items()},
            model_name=self.model_name,
            model_version=self.model_version,
        )

    # -----------------------------------------------------------------------
    # Public Classifier API
    # -----------------------------------------------------------------------

    def predict(self, text: str) -> ClassificationResult:
        if self.pipeline is None:
            return self._heuristic_predict(text)

        cleaned_text = [text if text.strip() else "general document overview text"]
        classes = list(self.pipeline.classes_)

        try:
            probas = self.pipeline.predict_proba(cleaned_text)[0]
        except Exception:
            return self._heuristic_predict(text)

        prob_dict = {str(c): float(p) for c, p in zip(classes, probas)}
        # Ensure all standard classes exist in dict
        for c in ALL_CLASSES:
            if c not in prob_dict:
                prob_dict[c] = 0.0

        best_class = max(prob_dict, key=prob_dict.get)
        confidence = float(prob_dict[best_class])

        # If highest confidence is very weak or flat across all classes, use general_document
        if confidence < 0.20:
            best_class = "general_document"
            confidence = max(confidence, 0.35)

        return ClassificationResult(
            predicted_class=best_class,
            confidence=round(confidence, 4),
            probabilities={k: round(v, 4) for k, v in prob_dict.items()},
            model_name=self.model_name,
            model_version=self.model_version,
        )

    def predict_proba(self, text: str) -> Dict[str, float]:
        res = self.predict(text)
        return res.probabilities

    def get_model_info(self) -> Dict[str, str]:
        return {
            "model_name": self.model_name,
            "model_version": self.model_version,
            "model_path": self.model_path or "heuristic_in_memory",
        }


_classifier_singleton: Optional[Classifier] = None


def get_classifier(model_version: Optional[str] = None) -> Classifier:
    """Factory returning configured or versioned classifier, guaranteed to search all valid locations."""
    global _classifier_singleton
    settings = get_app_settings()
    model_dir = Path(settings.MODEL_ARTIFACTS_DIR)

    search_dirs = [
        model_dir,
        Path(__file__).resolve().parent.parent.parent / "data" / "models",
        Path(__file__).resolve().parent.parent.parent / "tests-data" / "models",
        Path.cwd() / "data" / "models",
        Path.cwd() / "backend" / "data" / "models",
        Path.cwd() / "tests-data" / "models",
        Path.cwd() / "backend" / "tests-data" / "models",
    ]

    target_files = []
    if model_version:
        target_files.append(f"classifier_{model_version}.joblib")
    target_files.extend(["classifier_v2.joblib", "classifier_v1.joblib"])

    for sdir in search_dirs:
        for fname in target_files:
            candidate = sdir / fname
            if candidate.exists():
                return SklearnDocumentClassifier(
                    model_path=str(candidate),
                    model_version=model_version or "v2.5.0",
                )

    if _classifier_singleton is None:
        _classifier_singleton = SklearnDocumentClassifier()
    return _classifier_singleton
