"""Evaluation helpers for the curriculum-grounded RAG backend.

This package is intentionally independent of ``app`` at import time: only the
optional LLM judge imports application code, and only when it is actually used.
"""

__all__ = ["metrics", "judge"]
