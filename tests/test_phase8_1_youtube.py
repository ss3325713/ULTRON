"""Tests for Phase 8.1: YouTube Learning Integration."""

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import config
from memory.db import MemoryDB
from study.assessments import AssessmentService
from study.repository import StudyRepository
from study.youtube_service import YouTubeLearningService, extract_chapters, parse_youtube_url


def _make_repo(tmp_path: Path) -> StudyRepository:
    db = MemoryDB(db_path=tmp_path / "yt_test.db", database_url="")
    return StudyRepository(db=db, auto_migrate=True)


def test_url_validation_and_chapters():
    vid1, url1 = parse_youtube_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=42s")
    assert vid1 == "dQw4w9WgXcQ"
    assert url1 == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

    vid2, _ = parse_youtube_url("https://youtu.be/dQw4w9WgXcQ")
    assert vid2 == "dQw4w9WgXcQ"

    vid3, _ = parse_youtube_url("https://www.youtube.com/shorts/dQw4w9WgXcQ")
    assert vid3 == "dQw4w9WgXcQ"

    with pytest.raises(ValueError):
        parse_youtube_url("https://vimeo.com/123456")

    chapters = extract_chapters("00:00 Intro\n05:30 Newton's Laws\n1:02:10 Summary")
    assert len(chapters) == 3
    assert chapters[1]["timestamp_sec"] == 330
    assert chapters[1]["title"] == "Newton's Laws"


def test_youtube_transcript_honesty_classification_and_progress(tmp_path: Path):
    repo = _make_repo(tmp_path)
    subj = repo.create_subject(name="Physics")
    goal = repo.create_academic_goal(title="JEE Prep", subject_id=subj["id"])
    node = repo.create_academic_node(
        goal_id=goal["id"],
        node_type="topic",
        title="Electromagnetism",
        subject_id=subj["id"],
    )

    def handler_no_transcript(request: httpx.Request) -> httpx.Response:
        if "oembed" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "title": "Electromagnetism Lecture 1 - Physics",
                    "author_name": "Prof. Test",
                    "thumbnail_url": "https://i.ytimg.com/vi/abcDEF12345/hqdefault.jpg",
                },
            )
        return httpx.Response(404)

    svc = YouTubeLearningService(
        repo=repo,
        assessments=AssessmentService(repo=repo),
        http_client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler_no_transcript)),
    )

    added = svc.add_video(url="https://www.youtube.com/watch?v=abcDEF12345")
    vid = added["video"]
    assert vid["subject_id"] == subj["id"]
    assert vid["topic_node_id"] == node["id"]
    assert vid["transcript_status"] == "unavailable"

    # Must refuse transcript summary when transcript is unavailable
    with pytest.raises(ValueError, match="unavailable"):
        svc.generate_summary(vid["id"])

    # Must refuse quiz when neither transcript nor sufficient notes exist
    with pytest.raises(ValueError, match="Insufficient"):
        svc.generate_quiz(vid["id"])

    # Progress & resume tracking
    prog = svc.update_progress(vid["id"], last_position_sec=450, watched_delta_sec=120, duration_sec=500)
    assert prog["last_position_sec"] == 450
    assert prog["progress_pct"] == 90.0
    assert prog["completion_status"] == "completed"

    # Timestamped note
    note = svc.add_note(vid["id"], timestamp_sec=125, content="Faraday's law explains induced EMF.")
    assert note["timestamp_sec"] == 125
    full = svc.get_video(vid["id"])
    assert len(full["notes"]) == 1


def test_youtube_with_transcript_summary_and_quiz(tmp_path: Path):
    repo = _make_repo(tmp_path)

    def handler_with_transcript(request: httpx.Request) -> httpx.Response:
        if "oembed" in str(request.url):
            return httpx.Response(200, json={"title": "Calculus Derivatives", "author_name": "MathLab"})
        if "timedtext" in str(request.url):
            xml = (
                "<transcript>"
                "<text start='0' dur='5'>Derivatives measure the instantaneous rate of change of a function.</text>"
                "<text start='5' dur='5'>The power rule states that the derivative of x to the n is n times x to the n minus 1.</text>"
                "</transcript>"
            )
            return httpx.Response(200, text=xml)
        return httpx.Response(404)

    svc = YouTubeLearningService(
        repo=repo,
        assessments=AssessmentService(repo=repo),
        http_client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler_with_transcript)),
    )

    added = svc.add_video(url="https://youtu.be/xyz12345678")
    vid = added["video"]
    assert vid["transcript_status"] == "available"
    assert added["classification"]["needs_confirmation"] is True

    summary_res = svc.generate_summary(vid["id"])
    assert "Derivatives" in summary_res["summary"]

    quiz_res = svc.generate_quiz(vid["id"], num_questions=2)
    assert "assessment" in quiz_res
    assert len(quiz_res["assessment"]["questions"]) == 2


def test_youtube_api_endpoints_auth():
    import server

    client = TestClient(server.app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 50000))
    assert client.get("/api/study/youtube").status_code == 401

    headers = {"Authorization": f"Bearer {config.ULTRON_API_TOKEN}"}
    r = client.get("/api/study/youtube", headers=headers)
    assert r.status_code == 200
    assert "videos" in r.json()


def _make_mock_client(status_code: int = 200, payload: dict | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if "youtube.com/oembed" in str(request.url):
            if status_code == 200:
                return httpx.Response(200, json=payload or {"title": "Mock Video", "author_name": "Mock Channel"})
            return httpx.Response(status_code, text="error")
        return httpx.Response(404, text="not found")

    transport = httpx.MockTransport(handler)
    return lambda: httpx.Client(transport=transport, timeout=5.0)


def _make_repo(tmp_path):
    from memory.db import MemoryDB
    from study.repository import StudyRepository

    tmp_db = MemoryDB(db_path=tmp_path / "study.db", database_url="")
    return StudyRepository(db=tmp_db, auto_migrate=True)


def test_shorts_and_unavailable_embed_handling(tmp_path):
    from study.youtube_service import YouTubeLearningService, parse_youtube_url

    vid, canonical = parse_youtube_url("https://www.youtube.com/shorts/AbCdEf12345?feature=share")
    assert vid == "AbCdEf12345"
    assert canonical == "https://www.youtube.com/watch?v=AbCdEf12345"

    repo = _make_repo(tmp_path)
    svc_restricted = YouTubeLearningService(repo=repo, http_client_factory=_make_mock_client(401))
    res_restricted = svc_restricted.add_video(url="https://www.youtube.com/shorts/AbCdEf12345")
    assert res_restricted["video"]["embed_allowed"] is False
    assert res_restricted["video"]["availability_status"] == "embed_restricted"

    svc_unavail = YouTubeLearningService(repo=repo, http_client_factory=_make_mock_client(404))
    res_unavail = svc_unavail.add_video(url="https://youtu.be/ZzYyXx98765")
    assert res_unavail["video"]["embed_allowed"] is False
    assert res_unavail["video"]["availability_status"] == "unavailable"


def test_watch_token_idempotency_and_seek_safety(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from study.youtube_service import YouTubeLearningService
    from study.youtube_router import create_youtube_router

    repo = _make_repo(tmp_path)
    svc = YouTubeLearningService(repo=repo, http_client_factory=_make_mock_client(200, {"title": "Waves Lecture", "author_name": "Physics Lab"}))
    added = svc.add_video(url="https://www.youtube.com/watch?v=Waves123456")["video"]

    app = FastAPI()
    app.include_router(create_youtube_router(require_auth_dep=lambda: None, service=svc))
    client = TestClient(app)

    # User jumps to 600s after watching only 10 real seconds -> watched_sec must be 10, not 600
    r1 = client.post(
        f"/api/study/youtube/{added['id']}/progress",
        json={"last_position_sec": 600, "watched_delta_sec": 10, "duration_sec": 1200, "watch_token": "seg-1"},
    )
    assert r1.status_code == 200
    assert r1.json()["video"]["watched_sec"] == 10
    assert r1.json()["video"]["last_position_sec"] == 600

    # Duplicate delivery with same watch_token must NOT double count watched_sec
    r_dup = client.post(
        f"/api/study/youtube/{added['id']}/progress",
        json={"last_position_sec": 605, "watched_delta_sec": 10, "duration_sec": 1200, "watch_token": "seg-1"},
    )
    assert r_dup.status_code == 200
    assert r_dup.json()["video"]["watched_sec"] == 10

    # New watch_token records the new elapsed watching time
    r2 = client.post(
        f"/api/study/youtube/{added['id']}/progress",
        json={"last_position_sec": 620, "watched_delta_sec": 15, "duration_sec": 1200, "watch_token": "seg-2"},
    )
    assert r2.status_code == 200
    assert r2.json()["video"]["watched_sec"] == 25


def test_academic_auto_organization_no_duplicates_and_library_sync(tmp_path):
    from study.knowledge import KnowledgeLibraryService
    from study.youtube_service import YouTubeLearningService

    repo = _make_repo(tmp_path)
    knowledge = KnowledgeLibraryService(repo=repo)
    subj = repo.create_subject(name="Physics")
    goal = repo.create_academic_goal(title="JEE Physics", subject_id=subj["id"])
    topic = repo.create_academic_node(goal_id=goal["id"], node_type="topic", title="Optics", subject_id=subj["id"])

    svc = YouTubeLearningService(
        repo=repo,
        knowledge=knowledge,
        http_client_factory=_make_mock_client(200, {"title": "Physics Ray Optics Complete Revision", "author_name": "Prof A"}),
    )
    added = svc.add_video(url="https://www.youtube.com/watch?v=Optics12345")["video"]
    assert added["subject_id"] == subj["id"]
    assert added["topic_node_id"] == topic["id"]
    assert added["knowledge_doc_id"]

    # Searchable inside Knowledge Library and filterable by topic_node_id
    by_topic = svc.list_videos(topic_node_id=topic["id"])
    assert len(by_topic) == 1 and by_topic[0]["id"] == added["id"]
    hits = knowledge.list_documents(q="Ray Optics")
    assert any(added["knowledge_doc_id"] == h["id"] for h in hits)

    # Confirm with new_topic_title should create once and never duplicate case-insensitively
    uncertain = svc.add_video(url="https://www.youtube.com/watch?v=Thermo12345")["video"]
    updated1 = svc.update_video(
        uncertain["id"],
        {"subject_id": subj["id"], "new_topic_title": "Thermodynamics", "classification_status": "confirmed"},
    )
    updated2 = svc.update_video(
        uncertain["id"],
        {"subject_id": subj["id"], "new_topic_title": "thermodynamics", "classification_status": "confirmed"},
    )
    assert updated1["topic_node_id"] == updated2["topic_node_id"]

    # Deleting video cleans up its Knowledge Library document
    svc.delete_video(added["id"])
    docs = knowledge.list_documents()
    assert all(d["id"] != added["knowledge_doc_id"] for d in docs)
