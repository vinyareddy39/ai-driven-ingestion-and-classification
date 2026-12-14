"""Unified magic-byte detection, validation, limits, archive/attachment unpacking, and real readers."""

from __future__ import annotations

import csv
import email
import html as html_lib
import io
import json
import os
import re
import uuid
import zipfile
from email import policy
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from xml.etree import ElementTree as ET

SUPPORTED_EXTENSIONS = {
    ".pdf", ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".heic", ".webp", ".bmp",
    ".docx", ".doc", ".rtf", ".odt",
    ".xlsx", ".xls", ".csv", ".tsv", ".ods",
    ".txt", ".md", ".eml", ".msg",
    ".pptx", ".ppt", ".html", ".xml", ".json", ".zip",
}

FORBIDDEN_EXTENSIONS = {
    ".exe", ".dll", ".bat", ".cmd", ".ps1", ".sh", ".vbs", ".js", ".msi", ".scr", ".com",
    ".docm", ".xlsm", ".pptm", ".dotm", ".xltm",
    ".mp3", ".wav", ".flac", ".aac", ".ogg", ".mp4", ".avi", ".mov", ".mkv", ".webm",
    ".iso", ".img", ".dmg", ".vhd", ".vmdk", ".bin",
}

MAX_FILE_BYTES = int(os.getenv("MAX_FILE_MB", "50") or "50") * 1024 * 1024
MAX_PAGES_PER_FILE = int(os.getenv("MAX_PAGES_PER_FILE", "100") or "100")
MAX_FILES_PER_BATCH = int(os.getenv("MAX_FILES_PER_BATCH", "500") or "500")
MAX_ZIP_DEPTH = int(os.getenv("MAX_ZIP_DEPTH", "3") or "3")
MAX_ZIP_FILES = int(os.getenv("MAX_ZIP_FILES", "50") or "50")
MAX_ZIP_UNCOMPRESSED_BYTES = int(os.getenv("MAX_ZIP_UNCOMPRESSED_MB", "100") or "100") * 1024 * 1024
MAX_FILE_SECONDS = int(os.getenv("MAX_FILE_SECONDS", "120") or "120")


def detect_real_format(file_path: str, claimed_name: str = "") -> Tuple[str, Optional[str]]:
    """
    Detect true format from magic bytes and container structure.
    Returns (detected_ext_or_status, rejection_reason_if_any).
    """
    claimed_ext = os.path.splitext(claimed_name or file_path)[1].lower()
    if claimed_ext in FORBIDDEN_EXTENSIONS:
        return "forbidden", "This file type is not supported"

    try:
        size = os.path.getsize(file_path)
        if size == 0:
            return "empty", "This file is empty"
        with open(file_path, "rb") as f:
            head = f.read(1024)
    except Exception:
        return "damaged", "This file is damaged"

    if not head:
        return "empty", "This file is empty"

    # Reject binary executables / scripts / media by magic bytes
    if head.startswith(b"MZ") or head.startswith(b"\x7fELF") or head.startswith(b"#!"):
        return "forbidden", "This file type is not supported"
    if len(head) > 12 and head[4:8] == b"ftyp" and head[8:12] in (b"mp41", b"mp42", b"isom", b"M4V ", b"qt  "):
        return "forbidden", "This file type is not supported"

    # Images & PDF
    if head.startswith(b"%PDF-"):
        try:
            import fitz
            with fitz.open(file_path) as _pdf:
                if not _pdf.needs_pass and len(_pdf) == 0:
                    return "damaged", "This file is damaged"
        except Exception:
            return "damaged", "This file is damaged"
        return ".pdf", None
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png", None
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg", None
    if head.startswith(b"II*\x00") or head.startswith(b"MM\x00*"):
        return ".tiff", None
    if head.startswith(b"BM"):
        return ".bmp", None
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp", None
    if len(head) > 12 and head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"hevc", b"mif1", b"msf1"):
        return ".heic", None
    if head.lstrip().startswith(b"{\\rtf"):
        return ".rtf", None

    # ZIP / OOXML / ODF
    if head.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(file_path, "r") as zf:
                names = zf.namelist()
                if any(n.endswith("vbaProject.bin") for n in names):
                    return "forbidden", "This file type is not supported"
                if "mimetype" in names:
                    mt = zf.read("mimetype").decode("utf-8", errors="ignore").strip()
                    if "opendocument.text" in mt:
                        return ".odt", None
                    if "opendocument.spreadsheet" in mt:
                        return ".ods", None
                if any(n.startswith("word/") for n in names):
                    return ".docx", None
                if any(n.startswith("xl/") for n in names):
                    return ".xlsx", None
                if any(n.startswith("ppt/") for n in names):
                    return ".pptx", None
                return ".zip", None
        except zipfile.BadZipFile:
            return "damaged", "This file is damaged"
        except Exception:
            return "damaged", "This file is damaged"

    # OLE2 Compound Document (.doc, .xls, .ppt, .msg)
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        try:
            import olefile
            with olefile.OleFileIO(file_path) as ole:
                entries = ["/".join(e) for e in ole.listdir()]
                if any("__substg1.0_" in e for e in entries):
                    return ".msg", None
                if any(e == "WordDocument" for e in entries):
                    return ".doc", None
                if any(e in ("Workbook", "Book") for e in entries):
                    return ".xls", None
                if any(e == "PowerPoint Document" for e in entries):
                    return ".ppt", None
        except Exception:
            return "damaged", "This file is damaged"
        return claimed_ext if claimed_ext in (".doc", ".xls", ".ppt", ".msg") else "unknown", None

    # Text-based formats
    if b"\x00" in head[:512]:
        return "unknown", "This file type is not supported"
    try:
        sample = head.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        try:
            sample = head.decode("latin-1")
        except Exception:
            return "unknown", "This file type is not supported"

    s_strip = sample.lstrip()
    if s_strip.startswith("{") or s_strip.startswith("["):
        return ".json", None
    if re.match(r"^<!DOCTYPE\s+html|^<html\b", s_strip, re.IGNORECASE):
        return ".html", None
    if s_strip.startswith("<?xml") or (s_strip.startswith("<") and ">" in s_strip[:200] and claimed_ext == ".xml"):
        return ".xml", None
    if any(re.search(rf"^{h}:", sample, re.MULTILINE | re.IGNORECASE) for h in ("From", "Subject", "Date", "Received", "Return-Path")) and claimed_ext in (".eml", ""):
        return ".eml", None
    if claimed_ext in (".csv", ".tsv", ".md", ".txt", ".eml", ".html", ".xml", ".json"):
        return claimed_ext, None
    if "\t" in sample and "\n" in sample:
        return ".tsv", None
    if "," in sample and "\n" in sample:
        return ".csv", None
    return ".txt", None


def extract_text_and_tables_for_format(file_path: str, real_ext: str) -> Dict[str, Any]:
    """
    Real reader for every supported non-image/non-PDF format.
    Returns {"pages_text": {1: "..."}, "tables": [...], "attachments": [(name, bytes), ...], "error": Optional[str]}.
    """
    ext = real_ext.lower()
    tables: List[Dict[str, Any]] = []
    attachments: List[Tuple[str, bytes]] = []
    pages_text: Dict[int, str] = {}

    try:
        if ext in (".txt", ".md"):
            txt = Path(file_path).read_text(encoding="utf-8", errors="replace").strip()
            if not txt:
                return {"pages_text": {}, "tables": [], "attachments": [], "error": "This file is empty"}
            pages_text[1] = txt

        elif ext in (".csv", ".tsv"):
            delim = "\t" if ext == ".tsv" else ","
            raw = Path(file_path).read_text(encoding="utf-8", errors="replace")
            rows = list(csv.reader(io.StringIO(raw), delimiter=delim))
            rows = [r for r in rows if any(c.strip() for c in r)]
            if not rows:
                return {"pages_text": {}, "tables": [], "attachments": [], "error": "This file is empty"}
            headers = [h.strip() or f"Col{i+1}" for i, h in enumerate(rows[0])]
            t_rows = [{headers[i]: (r[i].strip() if i < len(r) else "") for i in range(len(headers))} for r in rows[1:200]]
            if t_rows:
                tables.append({"headers": headers, "rows": t_rows, "page": 1})
            pages_text[1] = "\n".join(" | ".join(r) for r in rows[:200])

        elif ext == ".json":
            raw = Path(file_path).read_text(encoding="utf-8", errors="replace").strip()
            obj = json.loads(raw)
            def _flat(v, pref=""):
                out = []
                if isinstance(v, dict):
                    for k, val in v.items():
                        out.extend(_flat(val, f"{pref}.{k}" if pref else str(k)))
                elif isinstance(v, list):
                    for idx, val in enumerate(v[:50]):
                        out.extend(_flat(val, f"{pref}[{idx}]"))
                else:
                    out.append(f"{pref}: {v}")
                return out
            pages_text[1] = "\n".join(_flat(obj)) or raw

        elif ext == ".html":
            from lxml import html as lxml_html
            raw = Path(file_path).read_text(encoding="utf-8", errors="replace")
            doc = lxml_html.fromstring(raw)
            for bad in doc.xpath("//script|//style"):
                bad.drop_tree()
            pages_text[1] = "\n".join(line.strip() for line in doc.text_content().splitlines() if line.strip())

        elif ext == ".xml":
            raw = Path(file_path).read_bytes()
            root = ET.fromstring(raw)
            lines = []
            for el in root.iter():
                txt = (el.text or "").strip()
                tag = el.tag.split("}")[-1]
                if txt:
                    lines.append(f"{tag}: {txt}")
            pages_text[1] = "\n".join(lines)

        elif ext == ".rtf":
            from striprtf.striprtf import rtf_to_text
            raw = Path(file_path).read_text(encoding="utf-8", errors="replace")
            txt = rtf_to_text(raw).strip()
            if not txt:
                return {"pages_text": {}, "tables": [], "attachments": [], "error": "This file is empty"}
            pages_text[1] = txt

        elif ext == ".docx":
            import docx
            d = docx.Document(file_path)
            parts = [p.text.strip() for p in d.paragraphs if p.text.strip()]
            for tbl in d.tables:
                t_rows = [[c.text.strip() for c in row.cells] for row in tbl.rows]
                if len(t_rows) >= 2:
                    hdr = [h or f"Col{i+1}" for i, h in enumerate(t_rows[0])]
                    tables.append({"headers": hdr, "rows": [{hdr[i]: r[i] for i in range(min(len(hdr), len(r)))} for r in t_rows[1:]], "page": 1})
                parts.extend(" | ".join(r) for r in t_rows)
            pages_text[1] = "\n".join(parts)

        elif ext == ".doc":
            import olefile
            with olefile.OleFileIO(file_path) as ole:
                # Extract readable ASCII/UTF-16LE runs from WordDocument stream without dumping raw binary garbage
                data = ole.openstream("WordDocument").read() if ole.exists("WordDocument") else b""
                runs = re.findall(rb"[A-Za-z0-9][A-Za-z0-9\s.,:/@#\-()]{4,}", data)
                pages_text[1] = "\n".join(r.decode("ascii", errors="ignore").strip() for r in runs[:300])

        elif ext == ".odt":
            with zipfile.ZipFile(file_path, "r") as zf:
                root = ET.fromstring(zf.read("content.xml"))
                txt = "\n".join(t.strip() for t in root.itertext() if t.strip())
                pages_text[1] = txt

        elif ext == ".xlsx":
            import openpyxl
            wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
            lines = []
            for sname in wb.sheetnames[:10]:
                ws = wb[sname]
                srows = [["" if v is None else str(v).strip() for v in r] for r in ws.iter_rows(values_only=True)]
                srows = [r for r in srows if any(r)]
                if srows:
                    hdr = [h or f"Col{i+1}" for i, h in enumerate(srows[0])]
                    if len(srows) > 1:
                        tables.append({"headers": hdr, "rows": [{hdr[i]: r[i] for i in range(min(len(hdr), len(r)))} for r in srows[1:200]], "page": 1})
                    lines.extend(" | ".join(r) for r in srows[:200])
            pages_text[1] = "\n".join(lines)

        elif ext == ".xls":
            import xlrd
            wb = xlrd.open_workbook(file_path)
            lines = []
            for sidx in range(min(wb.nsheets, 10)):
                sh = wb.sheet_by_index(sidx)
                srows = [[str(sh.cell_value(r, c)).strip() for c in range(sh.ncols)] for r in range(min(sh.nrows, 200))]
                srows = [r for r in srows if any(r)]
                if srows:
                    hdr = [h or f"Col{i+1}" for i, h in enumerate(srows[0])]
                    if len(srows) > 1:
                        tables.append({"headers": hdr, "rows": [{hdr[i]: r[i] for i in range(min(len(hdr), len(r)))} for r in srows[1:]], "page": 1})
                    lines.extend(" | ".join(r) for r in srows)
            pages_text[1] = "\n".join(lines)

        elif ext == ".ods":
            with zipfile.ZipFile(file_path, "r") as zf:
                root = ET.fromstring(zf.read("content.xml"))
                lines = []
                for row_el in root.iter():
                    if row_el.tag.endswith("table-row"):
                        cells = ["".join(c.itertext()).strip() for c in row_el if c.tag.endswith("table-cell")]
                        if any(cells):
                            lines.append(" | ".join(cells))
                pages_text[1] = "\n".join(lines[:200])

        elif ext == ".pptx":
            with zipfile.ZipFile(file_path, "r") as zf:
                slides = sorted([n for n in zf.namelist() if re.match(r"^ppt/slides/slide\d+\.xml$", n)])
                if len(slides) > MAX_PAGES_PER_FILE:
                    return {"pages_text": {}, "tables": [], "attachments": [], "error": f"Exceeds {MAX_PAGES_PER_FILE} pages limit"}
                for idx, sname in enumerate(slides, 1):
                    root = ET.fromstring(zf.read(sname))
                    stxt = "\n".join(t.strip() for t in root.itertext() if t.strip())
                    if stxt:
                        pages_text[idx] = stxt

        elif ext == ".ppt":
            import olefile
            with olefile.OleFileIO(file_path) as ole:
                data = ole.openstream("PowerPoint Document").read() if ole.exists("PowerPoint Document") else b""
                runs = re.findall(rb"[A-Za-z0-9][A-Za-z0-9\s.,:/@#\-()]{4,}", data)
                pages_text[1] = "\n".join(r.decode("ascii", errors="ignore").strip() for r in runs[:300])

        elif ext == ".eml":
            msg = email.message_from_bytes(Path(file_path).read_bytes(), policy=policy.default)
            hdrs = [f"{k}: {msg[k]}" for k in ("From", "To", "Subject", "Date") if msg[k]]
            body_parts = []
            if msg.is_multipart():
                for part in msg.walk():
                    disp = str(part.get_content_disposition() or "")
                    fn = part.get_filename()
                    if fn or disp == "attachment":
                        payload = part.get_payload(decode=True) or b""
                        if fn and payload:
                            attachments.append((fn, payload))
                    elif part.get_content_type() == "text/plain":
                        body_parts.append(part.get_content())
            else:
                body_parts.append(msg.get_content() if hasattr(msg, "get_content") else str(msg.get_payload()))
            pages_text[1] = "\n".join(hdrs + ["", *(str(b) for b in body_parts)]).strip()

        elif ext == ".msg":
            import extract_msg
            with extract_msg.Message(file_path) as m:
                hdrs = [f"From: {m.sender}", f"To: {m.to}", f"Subject: {m.subject}", f"Date: {m.date}"]
                pages_text[1] = "\n".join([h for h in hdrs if not h.endswith("None")] + ["", m.body or ""]).strip()
                for att in m.attachments or []:
                    fn = getattr(att, "longFilename", None) or getattr(att, "shortFilename", None)
                    data = getattr(att, "data", None)
                    if fn and isinstance(data, (bytes, bytearray)):
                        attachments.append((fn, bytes(data)))

    except Exception as exc:
        msg_l = str(exc).lower()
        if "password" in msg_l or "encrypted" in msg_l:
            return {"pages_text": {}, "tables": [], "attachments": [], "error": "This file is password-protected"}
        return {"pages_text": {}, "tables": [], "attachments": [], "error": "This file is damaged"}

    if not any(v.strip() for v in pages_text.values()) and not tables:
        return {"pages_text": {}, "tables": [], "attachments": [], "error": "This file is empty"}
    return {"pages_text": pages_text, "tables": tables, "attachments": attachments, "error": None}


def unpack_zip_safely(zip_path: str, dest_dir: str, depth: int = 1) -> Tuple[List[Tuple[str, str]], Optional[str]]:
    """
    Safely unpack a ZIP archive respecting depth, file-count, and uncompressed-size limits.
    Returns ([(member_rel_path, extracted_disk_path), ...], error_message).
    """
    if depth > MAX_ZIP_DEPTH:
        return [], f"ZIP archive exceeds maximum nesting depth of {MAX_ZIP_DEPTH}"
    out_files: List[Tuple[str, str]] = []
    total_bytes = 0
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            infos = [zi for zi in zf.infolist() if not zi.is_dir()]
            if len(infos) > MAX_ZIP_FILES:
                return [], f"ZIP archive exceeds maximum of {MAX_ZIP_FILES} files"
            for zi in infos:
                if zi.flag_bits & 0x1:
                    return [], "This file is password-protected"
                total_bytes += zi.file_size
                if total_bytes > MAX_ZIP_UNCOMPRESSED_BYTES:
                    return [], f"ZIP uncompressed content exceeds {MAX_ZIP_UNCOMPRESSED_BYTES // (1024*1024)} MB limit"
                safe_name = os.path.basename(zi.filename)
                if not safe_name or safe_name.startswith("."):
                    continue
                target = os.path.join(dest_dir, f"{uuid.uuid4().hex[:8]}_{safe_name}")
                with zf.open(zi, "r") as src, open(target, "wb") as dst:
                    dst.write(src.read())
                if safe_name.lower().endswith(".zip"):
                    sub_files, sub_err = unpack_zip_safely(target, dest_dir, depth + 1)
                    if sub_err:
                        return [], sub_err
                    out_files.extend(sub_files)
                else:
                    out_files.append((zi.filename, target))
    except zipfile.BadZipFile:
        return [], "This file is damaged"
    except Exception:
        return [], "This file is damaged"
    return out_files, None
