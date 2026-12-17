"""Court report rendering (docs/FEATURES_B1.md §8): one report model, three renderers (HTML, PDF, DOCX)."""
from __future__ import annotations

from .model import (DEFAULT_MARKING, DEFAULT_TITLE, FORMATS, INCLUDE_DEFAULTS, SettingsError, build_model,
                    iter_headings, normalise_settings, validate_against_case)

EXTENSIONS = {"html": "html", "pdf": "pdf", "docx": "docx"}
MEDIA_TYPES = {"html": "text/html; charset=utf-8", "pdf": "application/pdf",
               "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


def render(model: dict, fmt: str) -> bytes:
    """Render the model in one format ('html' | 'pdf' | 'docx'). Renderers are imported lazily."""
    if fmt == "html":
        from .html_render import render_html
        return render_html(model)
    if fmt == "pdf":
        from .pdf_render import render_pdf
        return render_pdf(model)
    if fmt == "docx":
        from .docx_render import render_docx
        return render_docx(model)
    raise ValueError(f"Unsupported report format: {fmt}")


__all__ = ["DEFAULT_MARKING", "DEFAULT_TITLE", "EXTENSIONS", "FORMATS", "INCLUDE_DEFAULTS", "MEDIA_TYPES",
           "SettingsError", "build_model", "iter_headings", "normalise_settings", "render", "validate_against_case"]
