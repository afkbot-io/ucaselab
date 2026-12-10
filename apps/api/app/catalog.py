"""Shared bounded catalog queries and independent, project-local label dictionaries."""

import unicodedata
from typing import Annotated, Literal

from pydantic import Field
from sqlalchemy import Text, cast, func, or_, select

from . import models as m
from .security import fail

Limit = Annotated[int, Field(ge=1, le=1000)]
Offset = Annotated[int, Field(ge=0)]
Search = Annotated[str, Field(max_length=500)]
LabelScope = Literal["use_cases", "specifications", "platforms"]
Sort = Literal["title", "title_desc", "created", "created_desc"]


def text_filter(query, search, *columns):
    # Базовая локаль PostgreSQL может считать регистр только для ASCII.
    cyrillic = "АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ"
    normalized = [func.translate(cast(column, Text), cyrillic, cyrillic.lower()) for column in columns]
    for word in search.strip().lower().split():
        pattern = "%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        query = query.where(or_(*(column.ilike(pattern, escape="\\") for column in normalized)))
    return query


def order_query(query, model, sort, title=None):
    title = title if title is not None else getattr(model, "title", getattr(model, "name", model.id))
    column = func.lower(title) if sort.startswith("title") else model.created_at
    return query.order_by(column.desc() if sort.endswith("_desc") else column.asc(), model.id)


def page(ctx, query, serialize, limit=500, offset=0):
    total = ctx.db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    values = ctx.db.scalars(query.limit(limit).offset(offset)).all()
    return {
        "items": [serialize(v) for v in values],
        "total": total,
        "next_offset": offset + limit if offset + limit < total else None,
    }


def clean_label(value):
    return " ".join(unicodedata.normalize("NFKC", value).split())


def remember_labels(ctx, values, scope):
    if len(values) > (20 if scope == "platforms" else 30):
        fail("TOO_MANY_LABELS", "Выберите до 30 тегов или до 20 платформ")
    requested: dict[str, str] = {}
    for raw in values:
        value = clean_label(raw)
        if not value or len(value) > 80:
            fail("INVALID_LABEL", "Введите от 1 до 80 символов")
        requested.setdefault(value.casefold(), value)
    if not requested:
        return []
    known = {
        label.normalized: label.value
        for label in ctx.db.scalars(
            select(m.ProjectLabel).where(
                m.ProjectLabel.project_id == ctx.project_id,
                m.ProjectLabel.scope == scope,
                m.ProjectLabel.normalized.in_(requested),
            )
        )
    }
    defaults = {value.casefold(): value for value in ("Web", "iOS", "Android", "API", "Desktop")}
    result = []
    for key, value in requested.items():
        if key in known:
            value = known[key]
        else:
            if scope == "platforms":
                value = defaults.get(key, value)
            ctx.db.add(m.ProjectLabel(project_id=ctx.project_id, scope=scope, normalized=key, value=value))
        result.append(value)
    return result
