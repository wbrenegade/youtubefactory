"""Centralized tenant-aware data access. Every customer-facing query goes through these helpers so workspace scope is enforced
on the server. A resource in another workspace is reported as NOT FOUND (404): its existence is never confirmed."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, TypeVar

from fastapi import HTTPException
from sqlalchemy import Select, select
from sqlalchemy.orm import Session

T = TypeVar("T")
ROLE_RANK = {"member": 1, "admin": 2, "owner": 3}


@dataclass(frozen=True)
class TenantContext:
    user_id: str
    workspace_id: str
    role: str
    session_id: str
    email: str
    is_platform_admin: bool = False

    def require_role(self, minimum: str) -> None:
        if ROLE_RANK.get(self.role, 0) < ROLE_RANK[minimum]:
            raise HTTPException(status_code=403, detail="Your role in this workspace does not allow that.")


def scoped(stmt: Select, model: Any, ctx: TenantContext) -> Select:
    """Add the workspace filter. Models without workspace_id can never be queried through this helper."""
    if not hasattr(model, "workspace_id"):
        raise TypeError(f"{model.__name__} is not a tenant-scoped model")
    return stmt.where(model.workspace_id == ctx.workspace_id)


def list_owned(s: Session, model: type[T], ctx: TenantContext, *where: Any, order_by: Any = None, limit: int = 500) -> list[T]:
    stmt = scoped(select(model), model, ctx).where(*where)
    if order_by is not None:
        stmt = stmt.order_by(order_by)
    return list(s.scalars(stmt.limit(limit)))


def get_owned(s: Session, model: type[T], obj_id: str, ctx: TenantContext) -> T:
    if not isinstance(obj_id, str) or not obj_id or len(obj_id) > 80:
        raise HTTPException(status_code=404, detail="Not found.")
    obj = s.scalar(scoped(select(model), model, ctx).where(model.id == obj_id))  # type: ignore[attr-defined]
    if obj is None:
        raise HTTPException(status_code=404, detail="Not found.")
    return obj


def assert_same_workspace(obj: Any, workspace_id: str) -> None:
    """Defense in depth for background code paths (worker, scheduler) that load rows by id."""
    if getattr(obj, "workspace_id", None) != workspace_id:
        raise PermissionError("cross-tenant access blocked")
