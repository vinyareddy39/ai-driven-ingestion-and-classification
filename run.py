"""Cross-platform one-command development and production runner with dependency diagnostics.

Usage:
  python run.py
"""

import os
import sys
import shutil
import subprocess
import time

def check_dependencies():
    print("=" * 60)
    print(" 1. DEPENDENCY & ENVIRONMENT PRE-FLIGHT CHECK")
    print("=" * 60)

    # 1. Python version
    py_ver = sys.version_info
    print(f"[*] Python Version: {py_ver.major}.{py_ver.minor}.{py_ver.micro}")
    if py_ver < (3, 10):
        print("[!] ERROR: Python 3.10+ is required.")
        sys.exit(1)

    # 2. Node.js & npm
    node_cmd = shutil.which("node")
    npm_cmd = shutil.which("npm")
    if not node_cmd or not npm_cmd:
        print("[!] WARNING: Node.js / npm not found in system PATH. Frontend startup may fail.")
    else:
        print(f"[*] Node.js runtime: {node_cmd}")

    # 3. Tesseract OCR Engine check
    tess_cmd = shutil.which("tesseract") or os.getenv("TESSERACT_CMD")
    if tess_cmd and os.path.exists(tess_cmd):
        print(f"[*] Tesseract OCR Engine detected: {tess_cmd}")
    else:
        # Check standard Windows paths
        win_tess = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
        if os.path.exists(win_tess):
            print(f"[*] Tesseract OCR Engine detected: {win_tess}")
            os.environ["TESSERACT_CMD"] = win_tess
        else:
            print("[!] NOTICE: Tesseract OCR binary not found in standard system PATH.")
            print("    The pipeline will automatically fallback to PyMuPDF digital text extraction.")

    # 4. Check virtualenv & backend dependencies
    try:
        import fastapi
        import uvicorn
        import pydantic
        import sqlalchemy
        import fitz
        import bcrypt
        print("[*] Core backend Python libraries verified (FastAPI, PyMuPDF, Bcrypt, SQLAlchemy).")
    except ImportError as e:
        print(f"[!] ERROR: Missing backend dependency: {e}")
        print("    Please run: pip install -r backend/requirements.txt")
        sys.exit(1)

    print("-" * 60)

def main():
    check_dependencies()

    root_dir = os.path.abspath(os.path.dirname(__file__))
    backend_dir = os.path.join(root_dir, "backend")
    frontend_dir = os.path.join(root_dir, "frontend")

    print("\n" + "=" * 60)
    print(" 2. STARTING SERVICES (LOCAL)")
    print("=" * 60)

    # Launch Backend
    print("[*] Launching Backend on http://127.0.0.1:8000 ...")
    env = os.environ.copy()
    env["PYTHONPATH"] = backend_dir + (os.pathsep + env.get("PYTHONPATH", ""))
    
    backend_proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.api.app:app", "--host", "127.0.0.1", "--port", "8000"],
        cwd=backend_dir,
        env=env
    )

    # Launch Frontend
    print("[*] Launching Frontend on http://localhost:5173 ...")
    npm_bin = "npm.cmd" if sys.platform == "win32" else "npm"
    frontend_proc = subprocess.Popen(
        [npm_bin, "run", "dev"],
        cwd=frontend_dir
    )

    print("\n" + "=" * 60)
    print(" SYSTEM READY")
    print(" Frontend: http://localhost:5173")
    print(" Backend:  http://127.0.0.1:8000/health/ready")
    print(" Press Ctrl+C to terminate all services.")
    print("=" * 60 + "\n")

    try:
        while True:
            time.sleep(1)
            if backend_proc.poll() is not None:
                print("[!] Backend exited unexpectedly.")
                break
            if frontend_proc.poll() is not None:
                print("[!] Frontend exited unexpectedly.")
                break
    except KeyboardInterrupt:
        print("\n[*] Stopping services...")
    finally:
        for p in [backend_proc, frontend_proc]:
            try:
                p.terminate()
                p.wait(timeout=2)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
        print("[*] All processes cleanly stopped.")

if __name__ == "__main__":
    main()
