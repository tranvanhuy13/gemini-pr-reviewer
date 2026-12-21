"""Vercel entrypoint for the shared GitHub App implementation."""

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / ".github" / "scripts"))

spec = importlib.util.spec_from_file_location(
    "github_app", ROOT / "github-app" / "app.py"
)
if spec is None or spec.loader is None:
    raise ImportError("Cannot load the GitHub App entrypoint")
github_app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(github_app)
app = github_app.app
