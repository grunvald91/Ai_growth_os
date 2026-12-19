"""Adapter for a Task already claimed by ServGo; no new queue or worker."""
from __future__ import annotations

from uuid import UUID

from app.models.domain import Task, TaskStatus

ASSIGNED_ROLE='sol06-orchestrator'


async def run_claimed_task(task: Task, *, product_id: UUID, runner, revision, passport, steps, inputs, approvals=None):
    """Call only from an authenticated, already-durable Task claim.

    The caller owns the Task status and retry schedule, as in other content workers.
    Product identity must come from the authorization boundary, not the passport or agent.
    The same Task ID is the stable project/checkpoint key across attempts.
    """
    if not isinstance(task,Task) or not isinstance(product_id,UUID) or task.product_id!=product_id:
        raise PermissionError('Task not found in authorized product')
    if task.assigned_agent!=ASSIGNED_ROLE or task.status!=TaskStatus.RUNNING or not isinstance(task.id,UUID):
        raise ValueError('Expected existing SOL-06 task')
    return await runner.run(tenant_id=str(product_id),project_id=str(task.id),revision=revision,
                            passport=passport,steps=steps,inputs=inputs,approvals=approvals)
