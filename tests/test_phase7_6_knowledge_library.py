"""Phase 7.6 Shared Knowledge Library tests."""

import base64
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from memory.db import MemoryDB
from memory.db_backend import ddl_sqlite_to_postgres
from study.knowledge import KnowledgeLibraryService, detect_document_type
from study.repository import StudyRepository


def _make_minimal_pdf_bytes(text: str = "Gauss Law relates electric flux to enclosed charge.") -> bytes:
    """Builds a minimal valid single-page PDF containing readable text."""
    stream_data = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    objects = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        b"4 0 obj << /Length " + str(len(stream_data)).encode("ascii") + b" >> stream\n" + stream_data + b"\nendstream endobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    return bytes(out)


def test_schema_and_security_validation(tmp_path: Path):
    repo = StudyRepository(MemoryDB(str(tmp_path / "k.db")))
    with repo._connect() as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert "knowledge_documents" in tables
    assert "knowledge_chunks" in tables

    pg_sql = ddl_sqlite_to_postgres("CREATE TABLE IF NOT EXISTS knowledge_documents (id TEXT PRIMARY KEY, created_at REAL NOT NULL);")
    assert "DOUBLE PRECISION" in pg_sql

    with pytest.raises(ValueError):
        detect_document_type(b"", "empty.txt")
    with pytest.raises(ValueError):
        detect_document_type(b"<html><script>alert(1)</script></html>", "evil.txt")
    with pytest.raises(ValueError):
        detect_document_type(b"\x7fELF\x00\x01\x02", "bin.txt")


def test_pdf_and_markdown_extraction_search_and_cleanup(tmp_path: Path):
    repo = StudyRepository(MemoryDB(str(tmp_path / "k2.db")))
    store_dir = tmp_path / "lib_files"
    svc = KnowledgeLibraryService(repo=repo, storage_dir=store_dir)

    pdf_bytes = _make_minimal_pdf_bytes("Coulomb law describes electrostatic force between charges.")
    pdf_doc = svc.upload_document(
        raw_bytes=pdf_bytes,
        filename="electrostatics.pdf",
        title="Electrostatics Notes",
        folder="Physics",
        tags="physics, electrostatics",
    )
    assert pdf_doc["processing_status"] == "ready"
    assert pdf_doc["page_count"] == 1
    assert len(pdf_doc["chunks"]) >= 1
    stored_file = store_dir / pdf_doc["storage_key"]
    assert stored_file.exists()

    md_doc = svc.create_note_document(
        title="Calculus Summary",
        content="# Derivatives\nThe derivative of x^2 is 2x.\n# Integrals\nIntegral of 2x is x^2.",
        folder="Mathematics",
        tags=["math", "calculus"],
    )
    assert md_doc["processing_status"] == "ready"
    assert len(md_doc["chunks"]) >= 2

    hits = svc.retrieve_relevant_chunks("electrostatic force charges", limit=3)
    assert len(hits) >= 1
    assert hits[0]["title"] == "Electrostatics Notes"
    assert hits[0]["citation"] == "[Electrostatics Notes, p. 1]"

    ctx = svc.format_context_block("electrostatic force", limit=2)
    assert "[Electrostatics Notes, p. 1]" in ctx

    # Rename & move
    updated = svc.update_document(pdf_doc["id"], title="Electrostatics Ch1", folder="JEE Physics")
    assert updated["title"] == "Electrostatics Ch1"
    assert updated["folder"] == "JEE Physics"

    # Delete removes both DB row/chunks and stored file
    assert svc.delete_document(pdf_doc["id"]) is True
    assert not stored_file.exists()
    assert svc.get_document(pdf_doc["id"]) is None


def test_knowledge_api_auth_upload_search_download_delete():
    from server import app

    unauth = TestClient(app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 50000))
    assert unauth.get("/api/knowledge/documents").status_code == 401

    client = TestClient(app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 50000))
    assert client.get("/").status_code == 200

    b64_pdf = base64.b64encode(_make_minimal_pdf_bytes("Kirchhoff voltage law in closed loops.")).decode("ascii")
    r_up = client.post(
        "/api/knowledge/documents/upload",
        json={
            "filename": "circuits.pdf",
            "title": "[TEST] Circuits PDF",
            "folder": "Physics",
            "tags": ["circuits", "kvl"],
            "file_base64": b64_pdf,
        },
    )
    assert r_up.status_code == 200
    doc = r_up.json()["document"]
    doc_id = doc["id"]

    try:
        r_search = client.get("/api/knowledge/search", params={"q": "Kirchhoff voltage"})
        assert r_search.status_code == 200
        assert any(hit["document_id"] == doc_id for hit in r_search.json()["results"])

        r_dl = client.get(f"/api/knowledge/documents/{doc_id}/download")
        assert r_dl.status_code == 200
        assert r_dl.headers.get("x-content-type-options") == "nosniff"
        assert "attachment" in (r_dl.headers.get("content-disposition") or "")

        r_patch = client.patch(f"/api/knowledge/documents/{doc_id}", json={"folder": "Archived"})
        assert r_patch.status_code == 200
        assert r_patch.json()["document"]["folder"] == "Archived"
    finally:
        r_del = client.delete(f"/api/knowledge/documents/{doc_id}")
        assert r_del.status_code == 200
