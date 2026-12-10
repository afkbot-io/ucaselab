"""Группы участников, их состав и подключения к проектам."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .db import get_db
from .models import Audit, GroupMember, ParticipantGroup, Project, ProjectGroup, User
from .security import Actor, authenticate, membership

router = APIRouter(prefix="/api/projects/{project_id}/groups")
GroupRole = Literal["developer", "tester"]


def cabinet(request: Request, db: Session = Depends(get_db)) -> Actor:
    actor = authenticate(db, request)
    if actor.token:
        raise HTTPException(403, "Управление группами доступно в браузере")
    return actor


def lock_project_access(db: Session, actor: Actor, project_id: str) -> None:
    db.get(Project, project_id, with_for_update=True)
    membership(db, actor, project_id, "owner")


def audit(db: Session, actor: Actor, project_id: str, action: str, group_id: str) -> None:
    db.add(
        Audit(
            project_id=project_id,
            actor_id=actor.user.id,
            action=f"group.{action}",
            resource_id=group_id,
            metadata_={"source": "web"},
        )
    )


class GroupName(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class GroupRoleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: GroupRole


class GroupMemberUpdate(GroupRoleUpdate):
    email: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=254)]


def can_edit(group: ParticipantGroup, principal: Actor) -> bool:
    return group.owner_id == principal.user.id


def group_for_project(
    db: Session,
    principal: Actor,
    project_id: str,
    group_id: UUID,
    *,
    edit: bool = False,
    all_projects: bool = False,
) -> ParticipantGroup:
    membership(db, principal, project_id, "owner")
    group = db.get(ParticipantGroup, str(group_id), with_for_update=True, populate_existing=True)
    if group is None:
        raise HTTPException(404, "Группа недоступна")
    if not can_edit(group, principal):
        grant = None if edit else db.get(ProjectGroup, (project_id, group.id))
        if grant is None:
            raise HTTPException(404, "Группа недоступна")
    if all_projects:
        projects = select(ProjectGroup.project_id).where(ProjectGroup.group_id == group.id)
        db.scalars(
            select(Project.id)
            .where(or_(Project.id == project_id, Project.id.in_(projects)))
            .order_by(Project.id)
            .with_for_update(of=Project)
        ).all()
    lock_project_access(db, principal, project_id)
    return group


def group_rows(db: Session, principal: Actor, project_id: str) -> list[dict]:
    members = (
        select(GroupMember.group_id, func.count().label("total")).group_by(GroupMember.group_id).subquery()
    )
    projects = (
        select(ProjectGroup.group_id, func.count().label("total")).group_by(ProjectGroup.group_id).subquery()
    )
    query = (
        select(
            ParticipantGroup,
            ProjectGroup.role,
            func.coalesce(members.c.total, 0),
            func.coalesce(projects.c.total, 0),
        )
        .outerjoin(
            ProjectGroup,
            (ProjectGroup.group_id == ParticipantGroup.id) & (ProjectGroup.project_id == project_id),
        )
        .outerjoin(members, members.c.group_id == ParticipantGroup.id)
        .outerjoin(projects, projects.c.group_id == ParticipantGroup.id)
        .order_by(ParticipantGroup.normalized_name, ParticipantGroup.id)
    )
    query = query.where(
        or_(ParticipantGroup.owner_id == principal.user.id, ProjectGroup.group_id.is_not(None))
    )
    return [
        {
            "id": group.id,
            "name": group.name,
            "role": role,
            "editable": can_edit(group, principal),
            "memberCount": count,
            "projectCount": total,
        }
        for group, role, count, total in db.execute(query)
    ]


@router.get("")
def list_groups(project_id: str, principal: Actor = Depends(cabinet), db: Session = Depends(get_db)):
    lock_project_access(db, principal, project_id)
    return group_rows(db, principal, project_id)


@router.post("", status_code=201)
def create_group(
    project_id: str,
    body: GroupName,
    principal: Actor = Depends(cabinet),
    db: Session = Depends(get_db),
):
    lock_project_access(db, principal, project_id)
    group = ParticipantGroup(name=body.name, normalized_name=body.name.casefold(), owner_id=principal.user.id)
    db.add(group)
    try:
        db.flush()
        result = {"id": group.id}
        audit(db, principal, project_id, "created", group.id)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Группа с таким названием уже есть") from exc
    return result


@router.patch("/{group_id}")
def rename_group(
    project_id: str,
    group_id: UUID,
    body: GroupName,
    principal: Actor = Depends(cabinet),
    db: Session = Depends(get_db),
):
    group = group_for_project(db, principal, project_id, group_id, edit=True)
    group.name, group.normalized_name = body.name, body.name.casefold()
    try:
        audit(db, principal, project_id, "renamed", str(group_id))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Группа с таким названием уже есть") from exc
    return {"ok": True}


@router.delete("/{group_id}/definition", status_code=204)
def delete_group(
    project_id: str,
    group_id: UUID,
    principal: Actor = Depends(cabinet),
    db: Session = Depends(get_db),
):
    group = group_for_project(db, principal, project_id, group_id, edit=True, all_projects=True)
    db.delete(group)
    db.flush()
    audit(db, principal, project_id, "deleted", str(group_id))
    db.commit()
    return Response(status_code=204)


@router.put("/{group_id}")
def grant_group(
    project_id: str,
    group_id: UUID,
    body: GroupRoleUpdate,
    principal: Actor = Depends(cabinet),
    db: Session = Depends(get_db),
):
    group = group_for_project(db, principal, project_id, group_id)
    db.execute(
        insert(ProjectGroup)
        .values(project_id=project_id, group_id=group.id, role=body.role)
        .on_conflict_do_update(
            index_elements=[ProjectGroup.project_id, ProjectGroup.group_id],
            set_={"role": body.role},
        )
    )
    audit(db, principal, project_id, "attached", str(group_id))
    db.commit()
    return {"ok": True}


@router.delete("/{group_id}", status_code=204)
def revoke_group(
    project_id: str,
    group_id: UUID,
    principal: Actor = Depends(cabinet),
    db: Session = Depends(get_db),
):
    group = group_for_project(db, principal, project_id, group_id)
    db.execute(
        delete(ProjectGroup).where(ProjectGroup.project_id == project_id, ProjectGroup.group_id == group.id)
    )
    audit(db, principal, project_id, "detached", str(group_id))
    db.commit()
    return Response(status_code=204)


@router.get("/{group_id}/members")
def list_members(
    project_id: str,
    group_id: UUID,
    principal: Actor = Depends(cabinet),
    db: Session = Depends(get_db),
):
    membership(db, principal, project_id, "owner")
    group = db.get(ParticipantGroup, str(group_id))
    if not group or not can_edit(group, principal):
        raise HTTPException(404, "Группа недоступна")
    rows = db.execute(
        select(User, GroupMember.role)
        .join(GroupMember, GroupMember.user_id == User.id)
        .where(GroupMember.group_id == group.id)
        .order_by(User.name, User.id)
    )
    return [{"id": user.id, "name": user.name, "email": user.email, "role": role} for user, role in rows]


@router.put("/{group_id}/members")
def set_member(
    project_id: str,
    group_id: UUID,
    body: GroupMemberUpdate,
    principal: Actor = Depends(cabinet),
    db: Session = Depends(get_db),
):
    group = group_for_project(db, principal, project_id, group_id, edit=True, all_projects=True)
    user = db.scalar(select(User).where((User.email == str(body.email).strip().casefold()) & User.verified))
    if user is None:
        raise HTTPException(404, "Участник с такой почтой не найден")
    db.execute(
        insert(GroupMember)
        .values(group_id=group.id, user_id=user.id, role=body.role)
        .on_conflict_do_update(
            index_elements=[GroupMember.group_id, GroupMember.user_id], set_={"role": body.role}
        )
    )
    audit(db, principal, project_id, "member_saved", str(group_id))
    db.commit()
    return {"ok": True}


@router.delete("/{group_id}/members/{user_id}", status_code=204)
def remove_member(
    project_id: str,
    group_id: UUID,
    user_id: UUID,
    principal: Actor = Depends(cabinet),
    db: Session = Depends(get_db),
):
    group = group_for_project(db, principal, project_id, group_id, edit=True, all_projects=True)
    db.execute(
        delete(GroupMember).where(GroupMember.group_id == group.id, GroupMember.user_id == str(user_id))
    )
    audit(db, principal, project_id, "member_removed", str(group_id))
    db.commit()
    return Response(status_code=204)
