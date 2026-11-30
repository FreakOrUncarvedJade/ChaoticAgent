from typing import Annotated

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from common.db import get_session
from common.errors import ConflictError, NotFoundError, ValidationError
from common.ids import new_id
from common.models import ScheduleTemplate, User
from constraints.dsl.models import ScheduleProblem
from constraints.dsl.templates import TEMPLATE_NAMES, load_template
from constraints.validators.semantics import validate_problem
from orchestrator.auth import current_user, require_admin

router = APIRouter(prefix="/v1/templates", tags=["templates"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
UserDep = Annotated[User, Depends(current_user)]
AdminDep = Annotated[User, Depends(require_admin)]

BUILTIN_NAMES = frozenset(TEMPLATE_NAMES)


class TemplateIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    payload: dict


class TemplateUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    payload: dict | None = None


class ValidateIn(BaseModel):
    payload: dict


def _reserved(name: str) -> bool:
    return name.strip().casefold() in BUILTIN_NAMES


def _problem(name: str, payload: dict) -> ScheduleProblem:
    try:
        problem = ScheduleProblem.model_validate(payload)
    except PydanticValidationError as exc:
        raise ValidationError(
            "模板内容不是合法的排班问题",
            details={"errors": exc.errors(include_url=False)},
        ) from exc
    return problem.model_copy(update={"template": name})


def _special_count(problem: ScheduleProblem) -> int:
    count = 0
    for employee in problem.employees:
        prefs = employee.preferences
        if (
            employee.unavailable
            or prefs.avoid_shifts
            or prefs.preferred_days_off
            or prefs.wanted_shifts
            or prefs.wanted_dates
            or prefs.avoid_dates
            or prefs.avoid_date_shifts
        ):
            count += 1
    return count


def _stats(problem: ScheduleProblem) -> dict:
    return {
        "shifts": len(problem.shifts),
        "employees": len(problem.employees),
        "constraints": len(problem.constraints),
        "days": problem.horizon.days,
        "special": _special_count(problem),
    }


def _builtin_item(name: str) -> dict:
    problem = load_template(name)
    return {
        "id": name,
        "name": name,
        "source": "builtin",
        "read_only": True,
        "stats": _stats(problem),
        "updated_at": None,
        "created_by": "",
        "invalid": False,
    }


def _custom_item(row: ScheduleTemplate) -> dict:
    try:
        problem = ScheduleProblem.model_validate(row.payload)
    except PydanticValidationError:
        return {
            "id": row.id,
            "name": row.name,
            "source": "custom",
            "read_only": False,
            "stats": None,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            "created_by": row.created_by,
            "invalid": True,
        }
    return {
        "id": row.id,
        "name": row.name,
        "source": "custom",
        "read_only": False,
        "stats": _stats(problem),
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "created_by": row.created_by,
        "invalid": False,
    }


def _detail(row: ScheduleTemplate) -> dict:
    problem = _problem(row.name, row.payload)
    return {
        "id": row.id,
        "name": row.name,
        "source": "custom",
        "read_only": False,
        "payload": problem.model_dump(mode="json"),
        "stats": _stats(problem),
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "created_by": row.created_by,
        "invalid": False,
    }


async def _get_custom(session: AsyncSession, template_id: str) -> ScheduleTemplate:
    row = await session.get(ScheduleTemplate, template_id)
    if row is None:
        raise NotFoundError("模板不存在", details={"template_id": template_id})
    return row


@router.get("")
async def list_templates(session: SessionDep, _user: UserDep) -> dict:
    rows = (
        await session.scalars(
            select(ScheduleTemplate).order_by(ScheduleTemplate.created_at, ScheduleTemplate.id)
        )
    ).all()
    return {
        "items": [_builtin_item(name) for name in TEMPLATE_NAMES]
        + [_custom_item(row) for row in rows]
    }


@router.post("/validate")
async def validate_template(body: ValidateIn, _user: UserDep) -> dict:
    problem = _problem("preview", body.payload)
    return validate_problem(problem).model_dump(mode="json")


@router.get("/{template_id}")
async def get_template(template_id: str, session: SessionDep, _user: UserDep) -> dict:
    if template_id in BUILTIN_NAMES:
        problem = load_template(template_id)
        return {
            "id": template_id,
            "name": template_id,
            "source": "builtin",
            "read_only": True,
            "payload": problem.model_dump(mode="json"),
            "stats": _stats(problem),
            "updated_at": None,
            "created_by": "",
            "invalid": False,
        }
    return _detail(await _get_custom(session, template_id))


@router.post("", status_code=201)
async def create_template(body: TemplateIn, session: SessionDep, user: AdminDep) -> dict:
    name = body.name.strip()
    if not name:
        raise ValidationError("模板名称不能为空")
    if _reserved(name):
        raise ConflictError("模板名称与内置模板冲突", details={"name": name})
    problem = _problem(name, body.payload)
    row = ScheduleTemplate(
        id=new_id("tpl_"),
        name=name,
        payload=problem.model_dump(mode="json"),
        created_by=user.username,
    )
    session.add(row)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise ConflictError("模板名称已存在", details={"name": name}) from exc
    return _detail(row)


@router.put("/{template_id}")
async def update_template(
    template_id: str, body: TemplateUpdateIn, session: SessionDep, _user: AdminDep
) -> dict:
    if template_id in BUILTIN_NAMES:
        raise ConflictError("内置模板不可修改", details={"template_id": template_id})
    row = await _get_custom(session, template_id)
    name = body.name.strip() if body.name is not None else row.name
    if not name:
        raise ValidationError("模板名称不能为空")
    if _reserved(name):
        raise ConflictError("模板名称与内置模板冲突", details={"name": name})
    payload = body.payload if body.payload is not None else row.payload
    problem = _problem(name, payload)

    row.name = name
    row.payload = problem.model_dump(mode="json")
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise ConflictError("模板名称已存在", details={"name": name}) from exc
    return _detail(row)


@router.delete("/{template_id}", status_code=204)
async def delete_template(template_id: str, session: SessionDep, _user: AdminDep) -> Response:
    if template_id in BUILTIN_NAMES:
        raise ConflictError("内置模板不可删除", details={"template_id": template_id})
    row = await _get_custom(session, template_id)
    await session.delete(row)
    await session.commit()
    return Response(status_code=204)
