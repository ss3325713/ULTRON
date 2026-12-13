#!/usr/bin/env python3
"""
Phase 7.4 — Academic Hierarchy & Adaptive Evidence Tests

Tests the repository layer directly against a fresh SQLite database:
1. Goal CRUD + status/priority handling
2. Node tree management (hierarchy, cascade delete)
3. Evidence recording (event-sourced, typed)
4. Mastery computation (evidence-weighted, confidence separation)
5. Weak-label protection (no weak-topic label from a single miss)
6. Cross-session persistence
"""

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from memory.db import MemoryDB
from study.repository import StudyRepository


def make_repo(tmpdir):
    db_path = os.path.join(tmpdir, "test.db")
    return StudyRepository(MemoryDB(db_path=db_path))


def test_goal_crud():
    """Goal CRUD with real schema fields."""
    print("Testing Goal CRUD...")

    with tempfile.TemporaryDirectory() as tmpdir:
        repo = make_repo(tmpdir)

        goal = repo.create_academic_goal(
            title="AWS Solutions Architect Associate",
            description="Certification prep",
            exam_name="AWS SAA-C03",
            exam_date="2026-06-15",
            target_date="2026-06-01",
            priority=3,
        )
        assert goal["title"] == "AWS Solutions Architect Associate"
        assert goal["status"] == "active"
        assert goal["exam_name"] == "AWS SAA-C03"
        goal_id = goal["id"]
        print("  ✓ Created goal with exam fields")

        fetched = repo.get_academic_goal(goal_id)
        assert fetched is not None and fetched["id"] == goal_id
        print("  ✓ Fetched goal by id")

        assert len(repo.list_academic_goals()) == 1
        assert len(repo.list_academic_goals(status="active")) == 1
        assert repo.list_academic_goals(status="completed") == []
        print("  ✓ Listed goals with status filter")

        updated = repo.update_academic_goal(goal_id, {"priority": 5, "status": "completed"})
        assert updated["priority"] == 5
        assert updated["status"] == "completed"
        assert updated["completed_at"] is not None, "completing should stamp completed_at"
        print("  ✓ Updated goal, completed_at stamped")

        assert repo.delete_academic_goal(goal_id) is True
        assert repo.get_academic_goal(goal_id) is None
        assert repo.delete_academic_goal(goal_id) is False
        print("  ✓ Deleted goal (second delete returns False)")

    print("Goal CRUD: PASSED\n")


def test_node_tree_management():
    """Node hierarchy with parent/child links and cascade deletes."""
    print("Testing Node Tree Management...")

    with tempfile.TemporaryDirectory() as tmpdir:
        repo = make_repo(tmpdir)

        goal = repo.create_academic_goal(title="Python Mastery")
        goal_id = goal["id"]

        root1 = repo.create_academic_node(goal_id=goal_id, node_type="course", title="Python Fundamentals")
        root2 = repo.create_academic_node(goal_id=goal_id, node_type="course", title="Advanced Python")
        child1 = repo.create_academic_node(goal_id=goal_id, node_type="chapter", title="Variables & Types",
                                           parent_node_id=root1["id"])
        child2 = repo.create_academic_node(goal_id=goal_id, node_type="chapter", title="Control Flow",
                                           parent_node_id=root1["id"])
        grandchild = repo.create_academic_node(goal_id=goal_id, node_type="concept", title="Type Hints",
                                               parent_node_id=child1["id"])
        print("  ✓ Created course -> chapter -> concept hierarchy")

        fetched = repo.get_academic_node(child1["id"])
        assert fetched["parent_node_id"] == root1["id"]
        print("  ✓ Node carries parent link")

        nodes = repo.list_academic_nodes(goal_id)
        assert len(nodes) == 5
        chapters = repo.list_academic_nodes(goal_id, node_type="chapter")
        assert len(chapters) == 2
        print("  ✓ Listed nodes with type filter")

        tree = repo.get_academic_tree(goal_id)
        assert tree["goal"]["id"] == goal_id
        assert len(tree["tree"]) == 2, "two course roots"
        fundamentals = next(n for n in tree["tree"] if n["title"] == "Python Fundamentals")
        assert len(fundamentals["children"]) == 2
        variables = next(n for n in fundamentals["children"] if n["title"] == "Variables & Types")
        assert len(variables["children"]) == 1 and variables["children"][0]["title"] == "Type Hints"
        print("  ✓ Tree nests course -> chapter -> concept correctly")

        updated = repo.update_academic_node(child1["id"], {"title": "Variables, Types & Hints", "is_milestone": 1})
        assert updated["title"] == "Variables, Types & Hints"
        assert updated["is_milestone"] == 1
        # metadata round-trip
        repo.update_academic_node(child1["id"], {"metadata": {"source": "syllabus", "pages": 42}})
        assert json.loads(repo.get_academic_node(child1["id"])["metadata_json"]) == {"source": "syllabus", "pages": 42}
        print("  ✓ Updated node title, milestone flag, metadata")

        # Deleting a subtree node cascades to its descendants (FK ON DELETE CASCADE)
        repo.delete_academic_node(root1["id"])
        remaining = repo.list_academic_nodes(goal_id)
        assert len(remaining) == 1 and remaining[0]["id"] == root2["id"]
        print("  ✓ Deleting a node cascades to children/grandchildren")

        # Deleting the goal cascades to remaining nodes
        repo.delete_academic_goal(goal_id)
        assert repo.list_academic_nodes(goal_id) == []
        print("  ✓ Deleting goal cascades to nodes")

    print("Node Tree Management: PASSED\n")


def test_evidence_recording():
    """Evidence is event-sourced and typed, linked to nodes."""
    print("Testing Evidence Recording...")

    with tempfile.TemporaryDirectory() as tmpdir:
        repo = make_repo(tmpdir)

        goal = repo.create_academic_goal(title="Evidence Test")
        node = repo.create_academic_node(goal_id=goal["id"], node_type="topic", title="Loops")

        ev1 = repo.add_academic_evidence(node_id=node["id"], evidence_type="quiz_correct",
                                         source_ref_type="quiz", source_ref_id="quiz-123",
                                         confidence_delta=0.1, metadata={"question_id": 7})
        assert ev1["evidence_type"] == "quiz_correct"
        assert ev1["confidence_delta"] == 0.1
        assert json.loads(ev1["metadata_json"]) == {"question_id": 7}
        assert ev1["demonstrated_at"] > 0
        print("  ✓ Created typed evidence with metadata")

        repo.add_academic_evidence(node_id=node["id"], evidence_type="quiz_incorrect")
        repo.add_academic_evidence(node_id=node["id"], evidence_type="flashcard_review")
        repo.add_academic_evidence(node_id=node["id"], evidence_type="session_logged")

        evidence = repo.list_academic_evidence(node["id"])
        assert len(evidence) == 4
        # Most recent first
        assert evidence[0]["demonstrated_at"] >= evidence[-1]["demonstrated_at"]
        print("  ✓ Listed evidence, newest first")

        quizzes = repo.list_academic_evidence(node["id"], evidence_type="quiz_correct")
        assert len(quizzes) == 1 and quizzes[0]["id"] == ev1["id"]
        print("  ✓ Filtered evidence by type")

        summary = repo.get_node_evidence_summary(node["id"])
        assert summary["total_events"] == 4
        assert summary["by_type"]["quiz_correct"]["count"] == 1
        assert summary["by_type"]["quiz_incorrect"]["count"] == 1
        assert len(summary["recent"]) == 4
        print("  ✓ Evidence summary groups by type")

        # Cascade: deleting the node removes its evidence
        node_id = node["id"]
        repo.delete_academic_node(node_id)
        assert repo.list_academic_evidence(node_id) == []
        print("  ✓ Node delete cascades to evidence")

    print("Evidence Recording: PASSED\n")


def test_mastery_computation():
    """Mastery is evidence-weighted; confidence scales with evidence count."""
    print("Testing Mastery Computation...")

    with tempfile.TemporaryDirectory() as tmpdir:
        repo = make_repo(tmpdir)

        goal = repo.create_academic_goal(title="Mastery Test")
        strong = repo.create_academic_node(goal_id=goal["id"], node_type="topic", title="Strong Node")
        weak = repo.create_academic_node(goal_id=goal["id"], node_type="topic", title="Weak Node")
        empty = repo.create_academic_node(goal_id=goal["id"], node_type="topic", title="No Evidence")

        # Strong: several correct answers + practice + review
        for _ in range(5):
            repo.add_academic_evidence(node_id=strong["id"], evidence_type="quiz_correct")
        repo.add_academic_evidence(node_id=strong["id"], evidence_type="practice_completed")
        repo.add_academic_evidence(node_id=strong["id"], evidence_type="flashcard_review")

        # Weak: one incorrect answer only
        repo.add_academic_evidence(node_id=weak["id"], evidence_type="quiz_incorrect")

        strong_m = repo.compute_node_mastery(strong["id"])
        assert strong_m["total_events"] == 7
        assert strong_m["mastery"] > 60, f"strong node should score high, got {strong_m['mastery']}"
        assert strong_m["confidence"] > 0.3
        assert strong_m["weak_label"] is False
        print(f"  ✓ Strong node: mastery {strong_m['mastery']}%, confidence {strong_m['confidence']}")

        weak_m = repo.compute_node_mastery(weak["id"])
        assert weak_m["total_events"] == 1
        # One miss must NOT produce a weak label (Phase 7.4 requirement)
        assert weak_m["weak_label"] is False
        print(f"  ✓ Weak node (single miss): mastery {weak_m['mastery']}%, NO weak label")

        empty_m = repo.compute_node_mastery(empty["id"])
        assert empty_m["total_events"] == 0
        assert empty_m["mastery"] == 0.0
        assert empty_m["confidence"] == 0.0
        assert empty_m["weak_label"] is False
        print(f"  ✓ No-evidence node: mastery 0, confidence 0")

        summary = repo.get_goal_mastery_summary(goal["id"])
        assert summary["node_count"] == 3
        assert summary["avg_mastery"] > 0
        titles = {n["node_title"] for n in summary["nodes"]}
        assert titles == {"Strong Node", "Weak Node", "No Evidence"}
        print(f"  ✓ Goal summary: avg mastery {summary['avg_mastery']}%, all nodes included")

    print("Mastery Computation: PASSED\n")


def test_confidence_separation():
    """Confidence (reliability of the mastery estimate) grows with evidence volume."""
    print("Testing Confidence Separation...")

    with tempfile.TemporaryDirectory() as tmpdir:
        repo = make_repo(tmpdir)

        goal = repo.create_academic_goal(title="Confidence Test")

        m_by_count = {}
        for count in (1, 3, 10):
            node = repo.create_academic_node(goal_id=goal["id"], node_type="topic", title=f"Node {count}")
            for _ in range(count):
                repo.add_academic_evidence(node_id=node["id"], evidence_type="quiz_correct")
            m = repo.compute_node_mastery(node["id"])
            m_by_count[count] = m

        assert m_by_count[1]["confidence"] < m_by_count[3]["confidence"] < m_by_count[10]["confidence"]
        # Same evidence mix -> same mastery regardless of volume
        assert m_by_count[1]["mastery"] == m_by_count[3]["mastery"] == m_by_count[10]["mastery"]
        # 10 events out of the 20-event saturation point -> not yet 1.0
        assert m_by_count[10]["confidence"] < 1.0
        print("  ✓ Confidence rises with evidence count; mastery stays stable")

        # quiz_incorrect drags mastery down only modestly (-0.3 vs +1.0)
        node = repo.create_academic_node(goal_id=goal["id"], node_type="topic", title="Mixed")
        for _ in range(4):
            repo.add_academic_evidence(node_id=node["id"], evidence_type="quiz_correct")
        repo.add_academic_evidence(node_id=node["id"], evidence_type="quiz_incorrect")
        mixed = repo.compute_node_mastery(node["id"])
        # (4*1.0 + 1*(-0.3)) / 5 = 0.74 -> 87
        assert 80 <= mixed["mastery"] <= 95, f"mixed node mastery {mixed['mastery']}"
        assert mixed["weak_label"] is False
        print(f"  ✓ One miss among five events: mastery {mixed['mastery']}% — not labeled weak")

    print("Confidence Separation: PASSED\n")


def test_cross_session_persistence():
    """Data persists across repository instances (fresh process simulation)."""
    print("Testing Cross-Session Persistence...")

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = os.path.join(tmpdir, "test.db")

        repo1 = StudyRepository(MemoryDB(db_path=db_path))
        goal = repo1.create_academic_goal(title="Persistent Goal", exam_name="TEST-101")
        node = repo1.create_academic_node(goal_id=goal["id"], node_type="chapter", title="Persistent Node")
        repo1.add_academic_evidence(node_id=node["id"], evidence_type="quiz_correct")
        repo1.add_academic_evidence(node_id=node["id"], evidence_type="quiz_correct")

        repo2 = StudyRepository(MemoryDB(db_path=db_path))

        goals = repo2.list_academic_goals()
        assert len(goals) == 1 and goals[0]["title"] == "Persistent Goal"
        print("  ✓ Goal persisted")

        nodes = repo2.list_academic_nodes(goal["id"])
        assert len(nodes) == 1 and nodes[0]["title"] == "Persistent Node"
        print("  ✓ Node persisted")

        evidence = repo2.list_academic_evidence(node["id"])
        assert len(evidence) == 2
        print("  ✓ Evidence persisted")

        mastery = repo2.compute_node_mastery(node["id"])
        assert mastery["total_events"] == 2
        print(f"  ✓ Mastery recomputed in new session: {mastery['mastery']}%")

        tree = repo2.get_academic_tree(goal["id"])
        assert tree["goal"]["id"] == goal["id"] and len(tree["tree"]) == 1
        print("  ✓ Tree structure intact")

    print("Cross-Session Persistence: PASSED\n")


def test_invalid_references_rejected():
    """FK constraints reject orphaned rows."""
    print("Testing Invalid References...")

    with tempfile.TemporaryDirectory() as tmpdir:
        repo = make_repo(tmpdir)
        goal = repo.create_academic_goal(title="FK Test")

        import sqlite3
        try:
            repo.create_academic_node(goal_id="no-such-goal", node_type="topic", title="Orphan")
            assert False, "should raise FK violation"
        except sqlite3.IntegrityError:
            print("  ✓ Node with unknown goal_id rejected")

        try:
            repo.create_academic_node(goal_id=goal["id"], node_type="topic", title="Orphan child",
                                      parent_node_id="no-such-parent")
            assert False, "should raise FK violation"
        except sqlite3.IntegrityError:
            print("  ✓ Node with unknown parent_node_id rejected")

        try:
            repo.add_academic_evidence(node_id="no-such-node", evidence_type="quiz_correct")
            assert False, "should raise FK violation"
        except sqlite3.IntegrityError:
            print("  ✓ Evidence with unknown node_id rejected")

        try:
            repo.create_academic_node(goal_id=goal["id"], node_type="bogus", title="Bad type")
            assert False, "should raise CHECK violation"
        except sqlite3.IntegrityError:
            print("  ✓ Invalid node_type rejected by CHECK constraint")

        try:
            repo.add_academic_evidence(node_id=repo.create_academic_node(
                goal_id=goal["id"], node_type="topic", title="T")["id"],
                evidence_type="bogus_evidence")
            assert False, "should raise CHECK violation"
        except sqlite3.IntegrityError:
            print("  ✓ Invalid evidence_type rejected by CHECK constraint")

    print("Invalid References: PASSED\n")


def run_all_tests():
    print("=" * 60)
    print("PHASE 7.4 — ACADEMIC HIERARCHY & ADAPTIVE EVIDENCE TESTS")
    print("=" * 60 + "\n")

    test_goal_crud()
    test_node_tree_management()
    test_evidence_recording()
    test_mastery_computation()
    test_confidence_separation()
    test_cross_session_persistence()
    test_invalid_references_rejected()

    print("=" * 60)
    print("ALL PHASE 7.4 TESTS PASSED")
    print("=" * 60)


if __name__ == "__main__":
    run_all_tests()
