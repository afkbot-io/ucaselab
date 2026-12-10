"""Действующая роль в проекте и отдельные прямые разрешения на секреты."""

from dataclasses import dataclass

from sqlalchemy import case, false, func, select, union_all
from sqlalchemy.orm import Session

from .models import GroupMember, Membership, ProjectGroup

ROLE_RANK = {"developer": 0, "tester": 1, "manager": 2, "owner": 3}
_direct = select(
    Membership.project_id, Membership.user_id, case(ROLE_RANK, value=Membership.role).label("rank")
)
_inherited = select(
    ProjectGroup.project_id,
    GroupMember.user_id,
    case(((ProjectGroup.role == "tester") & (GroupMember.role == "tester"), 1), else_=0).label("rank"),
).join_from(GroupMember, ProjectGroup, GroupMember.group_id == ProjectGroup.group_id)
_sources = union_all(_direct, _inherited).subquery()
_roles = (
    select(
        _sources.c.project_id,
        _sources.c.user_id,
        case({rank: role for role, rank in ROLE_RANK.items()}, value=func.max(_sources.c.rank)).label("role"),
    )
    .group_by(_sources.c.project_id, _sources.c.user_id)
    .subquery()
)
effective_memberships = (
    select(
        _roles.c.project_id,
        _roles.c.user_id,
        _roles.c.role,
        Membership.id.label("direct_id"),
        Membership.role.label("direct_role"),
        func.coalesce(Membership.can_read_secrets, false()).label("can_read_secrets"),
        func.coalesce(Membership.can_write_secrets, false()).label("can_write_secrets"),
    )
    .outerjoin(
        Membership, (Membership.project_id == _roles.c.project_id) & (Membership.user_id == _roles.c.user_id)
    )
    .subquery()
)


@dataclass(frozen=True)
class ProjectAccess:
    role: str
    direct_role: str | None
    can_read_secrets: bool
    can_write_secrets: bool


def effective_access(db: Session, project_id: str, user_id: str) -> ProjectAccess | None:
    access = effective_memberships.c
    row = db.execute(
        select(access.role, access.direct_role, access.can_read_secrets, access.can_write_secrets).where(
            access.project_id == project_id, access.user_id == user_id
        )
    ).one_or_none()
    return ProjectAccess(*row) if row else None
