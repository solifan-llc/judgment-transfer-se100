"""Verify SE100 demo content, PDFs, downloads and outcomes without a live service."""
from pathlib import Path
import subprocess
import sys


if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    if not (root / "voice" / "ggml-base.bin").is_file() or not (root / "voice" / "python").is_dir():
        raise SystemExit("Use prepare-se100-voice.py to stage the local voice runtime before this application test.")
    test = root / "acceptance-54" / "test-presentation-53.py"
    subprocess.run([sys.executable, "-B", str(test), "--application", str(root)], check=True)
