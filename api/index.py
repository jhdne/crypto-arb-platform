"""Vercel Python Serverless Function entrypoint."""
from __future__ import annotations

from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.server import ArbitrageHTTPHandler  # noqa: E402


class handler(ArbitrageHTTPHandler):
    """Vercel @vercel/python BaseHTTPRequestHandler entrypoint."""
