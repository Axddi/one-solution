from pathlib import Path

from app.permissions import matrix_markdown


def test_rbac_document_matches_permissions() -> None:
    doc = Path(__file__).resolve().parents[3] / "docs" / "rbac-matrix.md"
    assert doc.read_text(encoding="utf-8") == matrix_markdown()
