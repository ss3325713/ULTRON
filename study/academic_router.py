"""
Academic Hierarchy & Adaptive Evidence API Router (Phase 7.4)
"""
from fastapi import APIRouter, HTTPException, Body
from typing import Optional, List, Dict, Any
from pydantic import BaseModel

from .repository import StudyRepository

router = APIRouter(prefix="/api/study/academic", tags=["academic"])

repo = StudyRepository()


# ==================== Request/Response Models ====================
class AcademicGoalCreate(BaseModel):
    title: str
    description: str = ""
    exam_name: str = ""
    exam_date: Optional[str] = None
    target_date: Optional[str] = None
    parent_goal_id: Optional[str] = None
    subject_id: Optional[int] = None
    priority: int = 1
    sort_order: int = 0


class AcademicGoalUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    exam_name: Optional[str] = None
    exam_date: Optional[str] = None
    target_date: Optional[str] = None
    parent_goal_id: Optional[str] = None
    subject_id: Optional[int] = None
    status: Optional[str] = None
    priority: Optional[int] = None
    sort_order: Optional[int] = None


class AcademicNodeCreate(BaseModel):
    goal_id: str
    node_type: str
    title: str
    description: str = ""
    parent_node_id: Optional[str] = None
    subject_id: Optional[int] = None
    topic_id: Optional[int] = None
    sort_order: int = 0
    is_milestone: int = 0
    metadata: Optional[Dict[str, Any]] = None


class AcademicNodeUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    parent_node_id: Optional[str] = None
    subject_id: Optional[int] = None
    topic_id: Optional[int] = None
    sort_order: Optional[int] = None
    is_milestone: Optional[int] = None
    metadata: Optional[Dict[str, Any]] = None


class AcademicEvidenceCreate(BaseModel):
    node_id: str
    evidence_type: str
    source_ref_id: Optional[str] = None
    source_ref_type: Optional[str] = None
    confidence_delta: float = 0.0
    demonstrated_at: Optional[float] = None
    metadata: Optional[Dict[str, Any]] = None


# ==================== Academic Goals ====================
@router.get("/goals")
def list_academic_goals(status: Optional[str] = None):
    """List all academic goals, optionally filtered by status."""
    return repo.list_academic_goals(status)


@router.get("/goals/{goal_id}")
def get_academic_goal(goal_id: str):
    """Get a single academic goal by ID."""
    goal = repo.get_academic_goal(goal_id)
    if not goal:
        raise HTTPException(status_code=404, detail="Goal not found")
    return goal


@router.post("/goals")
def create_academic_goal(payload: AcademicGoalCreate):
    """Create a new academic goal."""
    return repo.create_academic_goal(
        title=payload.title,
        description=payload.description,
        exam_name=payload.exam_name,
        exam_date=payload.exam_date,
        target_date=payload.target_date,
        parent_goal_id=payload.parent_goal_id,
        subject_id=payload.subject_id,
        priority=payload.priority,
        sort_order=payload.sort_order,
    )


@router.patch("/goals/{goal_id}")
def update_academic_goal(goal_id: str, payload: AcademicGoalUpdate):
    """Update an academic goal."""
    updates = {k: v for k, v in payload.model_dump().items() if v is not None}
    goal = repo.update_academic_goal(goal_id, updates)
    if not goal:
        raise HTTPException(status_code=404, detail="Goal not found")
    return goal


@router.delete("/goals/{goal_id}")
def delete_academic_goal(goal_id: str):
    """Delete an academic goal."""
    success = repo.delete_academic_goal(goal_id)
    if not success:
        raise HTTPException(status_code=404, detail="Goal not found")
    return {"success": True}


@router.get("/goals/{goal_id}/tree")
def get_academic_tree(goal_id: str):
    """Get the full academic tree for a goal as nested structure."""
    tree = repo.get_academic_tree(goal_id)
    if not tree.get("goal"):
        raise HTTPException(status_code=404, detail="Goal not found")
    return tree


@router.get("/goals/{goal_id}/mastery")
def get_goal_mastery(goal_id: str):
    """Get mastery summary for all nodes in a goal."""
    goal = repo.get_academic_goal(goal_id)
    if not goal:
        raise HTTPException(status_code=404, detail="Goal not found")
    return repo.get_goal_mastery_summary(goal_id)


# ==================== Academic Nodes ====================
@router.get("/goals/{goal_id}/nodes")
def list_academic_nodes(goal_id: str, node_type: Optional[str] = None):
    """List academic nodes for a goal, optionally filtered by type."""
    goal = repo.get_academic_goal(goal_id)
    if not goal:
        raise HTTPException(status_code=404, detail="Goal not found")
    return repo.list_academic_nodes(goal_id, node_type)


@router.get("/nodes/{node_id}")
def get_academic_node(node_id: str):
    """Get a single academic node by ID."""
    node = repo.get_academic_node(node_id)
    if not node:
        raise HTTPException(status_code=404, detail="Node not found")
    return node


@router.post("/nodes")
def create_academic_node(payload: AcademicNodeCreate):
    """Create a new academic node."""
    return repo.create_academic_node(
        goal_id=payload.goal_id,
        node_type=payload.node_type,
        title=payload.title,
        description=payload.description,
        parent_node_id=payload.parent_node_id,
        subject_id=payload.subject_id,
        topic_id=payload.topic_id,
        sort_order=payload.sort_order,
        is_milestone=payload.is_milestone,
        metadata=payload.metadata,
    )


@router.patch("/nodes/{node_id}")
def update_academic_node(node_id: str, payload: AcademicNodeUpdate):
    """Update an academic node."""
    updates = {k: v for k, v in payload.model_dump().items() if v is not None}
    node = repo.update_academic_node(node_id, updates)
    if not node:
        raise HTTPException(status_code=404, detail="Node not found")
    return node


@router.delete("/nodes/{node_id}")
def delete_academic_node(node_id: str):
    """Delete an academic node."""
    success = repo.delete_academic_node(node_id)
    if not success:
        raise HTTPException(status_code=404, detail="Node not found")
    return {"success": True}


# ==================== Academic Evidence ====================
@router.post("/evidence")
def add_academic_evidence(payload: AcademicEvidenceCreate):
    """Add evidence for a node (quiz result, practice, flashcard review, etc.)."""
    return repo.add_academic_evidence(
        node_id=payload.node_id,
        evidence_type=payload.evidence_type,
        source_ref_id=payload.source_ref_id,
        source_ref_type=payload.source_ref_type,
        confidence_delta=payload.confidence_delta,
        demonstrated_at=payload.demonstrated_at,
        metadata=payload.metadata,
    )


@router.get("/nodes/{node_id}/evidence")
def list_academic_evidence(node_id: str, evidence_type: Optional[str] = None, limit: int = 50):
    """List evidence for a node."""
    node = repo.get_academic_node(node_id)
    if not node:
        raise HTTPException(status_code=404, detail="Node not found")
    return repo.list_academic_evidence(node_id, evidence_type, limit)


@router.get("/nodes/{node_id}/evidence/summary")
def get_node_evidence_summary(node_id: str):
    """Get evidence summary for a node."""
    node = repo.get_academic_node(node_id)
    if not node:
        raise HTTPException(status_code=404, detail="Node not found")
    return repo.get_node_evidence_summary(node_id)


@router.get("/nodes/{node_id}/mastery")
def get_node_mastery(node_id: str):
    """Get mastery computation for a node."""
    node = repo.get_academic_node(node_id)
    if not node:
        raise HTTPException(status_code=404, detail="Node not found")
    return repo.compute_node_mastery(node_id)