"""Every receipt and document upload names extensions and MIME types.

The file picker of the Home Assistant app for Android does not work reliably
when a file field lists extensions only (panel upload, 30.12.2026).
"""

from pathlib import Path
import re

BASE = Path(__file__).resolve().parents[1] / "custom_components" / "ford_triplog"
MIME_TYPES = ("application/pdf", "image/jpeg", "image/png", "image/webp")


def _filters() -> list[str]:
    # Join adjacent Python strings that are split over several lines.
    source = re.sub(r'"\s*\n\s*"', "", (BASE / "config_flow.py").read_text("utf-8"))
    source += (BASE / "frontend" / "logbook.js").read_text("utf-8")
    # A lone ".webp" is a list entry elsewhere, not a file filter.
    return re.findall(r'"([^"\n]*,\.webp[^"\n]*)"', source)


def test_document_uploads_name_the_mime_types() -> None:
    filters = _filters()
    assert len(filters) >= 10
    for value in filters:
        assert all(mime in value.split(",") for mime in MIME_TYPES), value


def test_panel_receipt_field_uses_the_shared_filter() -> None:
    script = (BASE / "frontend" / "logbook.js").read_text("utf-8")
    assert '"file").accept = RECEIPT_TYPES' in script
