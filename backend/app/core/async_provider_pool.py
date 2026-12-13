"""Lightweight asyncio + httpx.AsyncClient Vision/LLM pool for concurrent batch processing.

Runs 10-15 concurrent external Vision/LLM requests in a single background event loop
(<20 MB RAM) instead of spawning heavy OS threads, while keeping local CPU work bounded.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from typing import Any, Coroutine, Dict, List, Optional, Tuple

import httpx

from app.core.personal_details import (
    SINGLE_PASS_SYSTEM_PROMPT,
    _build_document_prompt,
    _external_ai_allowed,
    _parse_single_pass_json,
    _render_page_images_b64,
    extract_personal_items_from_tables,
    validate_single_pass_fields,
    verify_tables_against_image,
)

logger = logging.getLogger("core.async_provider_pool")

_loop: Optional[asyncio.AbstractEventLoop] = None
_loop_thread: Optional[threading.Thread] = None
_loop_lock = threading.Lock()
_client: Optional[httpx.AsyncClient] = None
_semaphore: Optional[asyncio.Semaphore] = None
_model_cooldown_until: Dict[str, float] = {}
_groq_cooldown_until: float = 0.0


def _get_concurrency() -> int:
    return max(2, min(20, int(os.getenv("ASYNC_VISION_CONCURRENCY", "5") or 5)))


def _quick_tesseract_ocr(stored_path: str, page_nums: List[int]) -> str:
    """Fast single-pass Tesseract OCR (~1-2s) for Groq text fallback when all Gemini Vision models are rate-limited."""
    import io
    import pytesseract
    from PIL import Image

    ext = os.path.splitext(stored_path or "")[1].lower()
    chunks: List[str] = []
    try:
        if ext == ".pdf":
            import fitz
            with fitz.open(stored_path) as doc:
                for p in page_nums[:4]:
                    if 1 <= p <= len(doc):
                        pix = doc[p - 1].get_pixmap(dpi=100)
                        with Image.open(io.BytesIO(pix.tobytes("png"))) as im:
                            txt = pytesseract.image_to_string(im, config="--psm 6")
                            if txt.strip():
                                chunks.append(f"--- PAGE {p} ---\n{txt.strip()}")
        elif ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"):
            with Image.open(stored_path) as im:
                if max(im.size) > 1600:
                    im.thumbnail((1600, 1600))
                txt = pytesseract.image_to_string(im.convert("RGB"), config="--psm 6")
                if txt.strip():
                    chunks.append(txt.strip())
    except Exception as e:
        logger.debug(f"Quick tesseract OCR failed for {stored_path}: {e}")
    return "\n\n".join(chunks).strip()


def _ensure_loop() -> asyncio.AbstractEventLoop:
    global _loop, _loop_thread
    if _loop is not None and _loop.is_running():
        return _loop
    with _loop_lock:
        if _loop is not None and _loop.is_running():
            return _loop
        ready = threading.Event()
        new_loop = asyncio.new_event_loop()

        def _runner():
            asyncio.set_event_loop(new_loop)
            ready.set()
            new_loop.run_forever()

        t = threading.Thread(target=_runner, name="async_vision_loop", daemon=True)
        t.start()
        ready.wait(timeout=5.0)
        _loop = new_loop
        _loop_thread = t
        return _loop


def _get_async_client() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(
            timeout=httpx.Timeout(25.0, connect=8.0),
            limits=httpx.Limits(max_connections=25, max_keepalive_connections=15),
        )
    return _client


def _get_semaphore() -> asyncio.Semaphore:
    global _semaphore
    if _semaphore is None:
        _semaphore = asyncio.Semaphore(_get_concurrency())
    return _semaphore


def submit_async_task(coro: Coroutine[Any, Any, Any]):
    """Schedule a coroutine onto the shared async vision event loop."""
    loop = _ensure_loop()
    return asyncio.run_coroutine_threadsafe(coro, loop)


async def _call_gemini_json_async(
    doc_prompt: str,
    page_images: List[Tuple[int, str, str]],
) -> Optional[Dict[str, Any]]:
    if not _external_ai_allowed():
        return None
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None

    models: List[str] = []
    for m in (
        "gemini-flash-lite-latest",
        "gemini-3.5-flash-lite",
        "gemini-3.8-flash",
        os.getenv("GEMINI_MODEL", "").strip(),
        "gemini-3.1-flash-lite",
        "gemini-flash-latest",
    ):
        if m and m not in models:
            models.append(m)

    parts: List[Dict[str, Any]] = [{"text": SINGLE_PASS_SYSTEM_PROMPT + "\n\n" + doc_prompt}]
    for _pnum, mime, b64 in (page_images or [])[:4]:
        parts.append({"inline_data": {"mime_type": mime, "data": b64}})

    now = time.monotonic()
    client = _get_async_client()
    for model in models:
        if now < _model_cooldown_until.get(model, 0.0):
            continue
        try:
            resp = await client.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}",
                json={
                    "contents": [{"parts": parts}],
                    "generationConfig": {
                        "temperature": 0.0,
                        "response_mime_type": "application/json",
                    },
                },
                timeout=14.0,
            )
            if resp.status_code == 200:
                data = resp.json()
                cands = data.get("candidates") or []
                if cands:
                    text = cands[0].get("content", {}).get("parts", [{}])[0].get("text", "")
                    parsed = _parse_single_pass_json(text)
                    if parsed is not None:
                        return parsed
            elif resp.status_code == 429:
                _model_cooldown_until[model] = time.monotonic() + 8.0
                logger.debug(f"Async Gemini {model} 429 -> cooldown 8s")
            elif resp.status_code in (404, 503):
                _model_cooldown_until[model] = time.monotonic() + 60.0
                logger.debug(f"Async Gemini {model} {resp.status_code} -> cooldown 60s")
            else:
                logger.debug(f"Async Gemini {model} returned {resp.status_code}: {resp.text[:160]}")
        except Exception as e:
            logger.debug(f"Async Gemini {model} error: {e}")
    return None


async def _call_groq_json_async(
    doc_prompt: str,
    page_images: Optional[List[Tuple[int, str, str]]] = None,
) -> Optional[Dict[str, Any]]:
    global _groq_cooldown_until
    if not _external_ai_allowed() or time.monotonic() < _groq_cooldown_until:
        return None
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key:
        return None

    models: List[str] = []
    if page_images:
        for m in ("meta-llama/llama-4-scout-17b-16e-instruct", "meta-llama/llama-4-maverick-17b-128e-instruct"):
            models.append(m)
    else:
        env_model = os.getenv("GROQ_MODEL", "").strip()
        if env_model:
            models.append(env_model)
        for m in ("qwen/qwen3.8-27b", "openai/gpt-oss-120b", "openai/gpt-oss-20b"):
            if m not in models:
                models.append(m)

    if page_images:
        user_content: Any = [{"type": "text", "text": doc_prompt}]
        for _pnum, mime, b64 in (page_images or [])[:4]:
            user_content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
    else:
        user_content = doc_prompt

    client = _get_async_client()
    for model in models:
        try:
            resp = await client.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": SINGLE_PASS_SYSTEM_PROMPT},
                        {"role": "user", "content": user_content},
                    ],
                    "temperature": 0.0,
                    "response_format": {"type": "json_object"},
                },
                timeout=18.0,
            )
            if resp.status_code == 200:
                content = resp.json()["choices"][0]["message"]["content"]
                parsed = _parse_single_pass_json(content)
                if parsed is not None:
                    return parsed
            elif resp.status_code == 429:
                _groq_cooldown_until = time.monotonic() + 5.0
                logger.debug(f"Async Groq {model} 429 -> cooldown 5s")
                return None
            else:
                logger.debug(f"Async Groq {model} returned {resp.status_code}: {resp.text[:160]}")
        except Exception as e:
            logger.debug(f"Async Groq {model} error: {e}")
    return None


async def extract_single_pass_async(
    stored_path: str,
    page_nums: Optional[List[int]] = None,
) -> Dict[str, Any]:
    """Run single-page or multi-page FAST_EXTERNAL_VISION extraction concurrently via httpx.AsyncClient."""
    target_pages = sorted(page_nums or [1])
    sem = _get_semaphore()

    async def _run_page(pnum: int) -> Tuple[int, Optional[Dict[str, Any]]]:
        page_images = await asyncio.to_thread(_render_page_images_b64, stored_path, [pnum])
        doc_prompt = _build_document_prompt({pnum: ""})
        ocr_text: Optional[str] = None

        max_waves = int(os.getenv("MAX_VISION_WAVES", "6") or "6")
        for wave in range(max_waves):
            async with sem:
                raw = await _call_gemini_json_async(doc_prompt, page_images)
            if raw is not None:
                return pnum, raw

            if ocr_text is None:
                ocr_text = await asyncio.to_thread(_quick_tesseract_ocr, stored_path, [pnum])
            if ocr_text:
                text_prompt = _build_document_prompt({pnum: ocr_text})
                async with sem:
                    raw = await _call_groq_json_async(text_prompt, None)
                if raw is not None:
                    return pnum, raw

            # Wait outside semaphore before retrying so rate-limit cooldowns can clear
            if wave < max_waves - 1:
                now_m = time.monotonic()
                gem_wait = max(0.0, min((_model_cooldown_until.get(m, 0.0) for m in ("gemini-flash-lite-latest", "gemini-3.5-flash-lite", "gemini-3.8-flash")), default=0.0) - now_m)
                groq_wait = max(0.0, _groq_cooldown_until - now_m) if ocr_text else 999.0
                sleep_s = max(2.0, min(max(min(gem_wait, groq_wait) + 0.5, 2.0), 15.0))
                await asyncio.sleep(sleep_s)

        # If both external APIs remain rate-limited after all waves, return local OCR key-value/PII fallback instead of failing
        if ocr_text and len(ocr_text.strip()) >= 3:
            fallback_fields: List[Dict[str, Any]] = []
            try:
                from app.core.extraction.pii_extractor import get_pii_extractor
                pii_res = get_pii_extractor().extract_and_enrich([], ocr_text, None, stored_path or "doc")
                for pf in pii_res.get("personal_fields", []) or []:
                    fallback_fields.append({
                        "label": pf.get("label") or pf.get("type") or "Detail",
                        "value": pf.get("value") or "",
                        "confidence": float(pf.get("confidence", 0.78) or 0.78),
                        "is_personal": True,
                        "is_sensitive": bool(pf.get("is_sensitive", False)),
                        "review": True,
                        "check_reason": "Extracted via local OCR fallback (API rate-limited)",
                    })
            except Exception:
                pass
            if not fallback_fields:
                for line in ocr_text.splitlines():
                    if ":" in line:
                        k, v = line.split(":", 1)
                        k, v = k.strip(), v.strip()
                        if 2 <= len(k) <= 45 and v:
                            fallback_fields.append({"label": k, "value": v, "confidence": 0.75, "review": True})
                            if len(fallback_fields) >= 20:
                                break
            if not fallback_fields:
                fallback_fields.append({"label": "Extracted Text", "value": ocr_text[:500], "confidence": 0.72, "review": True})
            return pnum, {"document_type": "Document", "fields": fallback_fields, "tables": []}
        return pnum, None

    if len(target_pages) == 1:
        pnum, raw = await _run_page(target_pages[0])
        if raw is None:
            return {"document_type": None, "fields": [], "tables": [], "failed_pages": []}
        validated_fields = validate_single_pass_fields(raw.get("fields", []), {pnum: ""})
        for f in validated_fields:
            f["page"] = pnum
        tables = []
        for tbl in raw.get("tables", []) or []:
            if isinstance(tbl, dict) and isinstance(tbl.get("headers"), list) and isinstance(tbl.get("rows"), list) and tbl["rows"]:
                tables.append({"headers": [str(h) for h in tbl["headers"]], "rows": tbl["rows"], "page": pnum})
        tables = verify_tables_against_image(tables)
        validated_fields.extend(extract_personal_items_from_tables(tables, validated_fields))
        return {"document_type": raw.get("document_type"), "fields": validated_fields, "tables": tables, "failed_pages": []}

    results = await asyncio.gather(*(_run_page(p) for p in target_pages))
    all_fields: List[Dict[str, Any]] = []
    all_tables: List[Dict[str, Any]] = []
    failed_pages: List[int] = []
    doc_type: Optional[str] = None
    for pnum, raw in results:
        if raw is None:
            failed_pages.append(pnum)
            continue
        if not doc_type and raw.get("document_type"):
            doc_type = raw.get("document_type")
        vf = validate_single_pass_fields(raw.get("fields", []), {pnum: ""})
        for f in vf:
            f["page"] = pnum
        all_fields.extend(vf)
        for tbl in raw.get("tables", []) or []:
            if isinstance(tbl, dict) and isinstance(tbl.get("headers"), list) and isinstance(tbl.get("rows"), list) and tbl["rows"]:
                all_tables.append({"headers": [str(h) for h in tbl["headers"]], "rows": tbl["rows"], "page": pnum})
    all_tables = verify_tables_against_image(all_tables)
    all_fields.extend(extract_personal_items_from_tables(all_tables, all_fields))
    return {"document_type": doc_type, "fields": all_fields, "tables": all_tables, "failed_pages": failed_pages}


async def extract_digital_text_async(
    pages_text: Dict[int, str],
    base_tables: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Run concurrent text-only LLM extraction for digital files/PDFs (zero image rendering or Tesseract)."""
    if not pages_text:
        return {"document_type": None, "fields": [], "tables": list(base_tables or []), "failed_pages": []}

    sem = _get_semaphore()
    # Combine up to 10 pages into one compact prompt to minimize API calls
    target_pages = sorted(pages_text.keys())[:10]
    trimmed_pages = {p: (pages_text[p] or "")[:4500] for p in target_pages}
    doc_prompt = _build_document_prompt(trimmed_pages)

    raw = None
    for wave in range(2):
        async with sem:
            raw = await _call_groq_json_async(doc_prompt, None)
        if raw is not None:
            break
        async with sem:
            raw = await _call_gemini_json_async(doc_prompt, [])
        if raw is not None:
            break
        if wave == 0:
            await asyncio.sleep(2.0)

    if raw is None:
        # Local deterministic key-value + PII fallback in <10ms (never fails on rate limit)
        joined = "\n".join(trimmed_pages[p] for p in target_pages)
        fb_fields: List[Dict[str, Any]] = []
        try:
            from app.core.extraction.pii_extractor import get_pii_extractor
            pii_res = get_pii_extractor().extract_and_enrich([], joined, None, "digital_doc")
            for pf in pii_res.get("personal_fields", []) or []:
                fb_fields.append({
                    "label": pf.get("label") or pf.get("type") or "Detail",
                    "value": pf.get("value") or "",
                    "confidence": float(pf.get("confidence", 0.78) or 0.78),
                    "is_personal": True,
                    "is_sensitive": bool(pf.get("is_sensitive", False)),
                    "review": True,
                })
        except Exception:
            pass
        for line in joined.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                k, v = k.strip(), v.strip()
                if 2 <= len(k) <= 45 and v:
                    fb_fields.append({"label": k, "value": v, "confidence": 0.78, "review": True})
                    if len(fb_fields) >= 25:
                        break
        if not fb_fields and joined.strip():
            fb_fields.append({"label": "Document Summary", "value": joined.strip()[:500], "confidence": 0.72, "review": True})
        return {
            "document_type": "Document",
            "fields": fb_fields,
            "tables": list(base_tables or []),
            "failed_pages": [],
        }

    validated_fields = validate_single_pass_fields(raw.get("fields", []), trimmed_pages)
    tables = list(base_tables or [])
    if not tables:
        for tbl in raw.get("tables", []) or []:
            if isinstance(tbl, dict) and isinstance(tbl.get("headers"), list) and isinstance(tbl.get("rows"), list) and tbl["rows"]:
                tables.append({"headers": [str(h) for h in tbl["headers"]], "rows": tbl["rows"], "page": int(tbl.get("page") or 1)})
    validated_fields.extend(extract_personal_items_from_tables(tables, validated_fields))
    return {
        "document_type": raw.get("document_type"),
        "fields": validated_fields,
        "tables": tables,
        "failed_pages": [],
    }
