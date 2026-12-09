"""Вход через Keycloak и привязка после проверки локального пароля."""

from datetime import timedelta

import httpx
import jwt
from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from starlette.responses import RedirectResponse

from .config import Settings
from .config import settings as get_settings
from .db import get_db
from .keycloak import (
    FLOW_SECONDS,
    authorization_url,
    local_target,
    random_token,
    subject_for_code,
    with_status,
)
from .models import KeycloakBinding, KeycloakFlow, User, now
from .security import digest, fail, rate_limit

router = APIRouter(prefix="/api/auth/keycloak")
FLOW_COOKIE = "ucaselab_keycloak_flow"
LINK_COOKIE = "ucaselab_keycloak_link"
COOKIE_PATH = "/api/auth"
MAX_FLOWS = 1000


def config_for(request: Request) -> Settings:
    settings = get_settings()
    if not settings.keycloak_issuer:
        fail("KEYCLOAK_DISABLED", "Вход через Keycloak отключён", 404)
    return settings


def set_flow_cookie(response: Response, settings: Settings, name: str, token: str) -> None:
    response.set_cookie(
        name,
        token,
        max_age=FLOW_SECONDS,
        path=COOKIE_PATH,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
    )


def policy(settings: Settings) -> str:
    return digest(
        settings.keycloak_issuer + "\n" + settings.keycloak_client_id + "\n" + settings.public_url.rstrip("/")
    )


def take_flow(db: Session, settings: Settings, state: str, browser: str, phase: str):
    return db.execute(
        delete(KeycloakFlow)
        .where(
            KeycloakFlow.id == digest(state),
            KeycloakFlow.browser == digest(browser),
            KeycloakFlow.phase == phase,
            KeycloakFlow.policy == policy(settings),
            KeycloakFlow.expires_at > now(),
        )
        .returning(
            KeycloakFlow.target, KeycloakFlow.nonce, KeycloakFlow.verifier, KeycloakFlow.subject
        )
    ).one_or_none()


@router.get("")
def keycloak_config(request: Request):
    return {"enabled": bool(get_settings().keycloak_issuer)}


@router.get("/login")
def start_login(request: Request, returnTo: str = "/", db: Session = Depends(get_db)):
    settings = config_for(request)
    rate_limit(db, f"keycloak-ip:{request.client.host if request.client else 'unknown'}", 40)
    state, nonce, verifier, browser = (random_token() for _ in range(4))
    if db.get_bind().dialect.name == "postgresql":
        db.execute(select(func.pg_advisory_xact_lock(917604721)))
    db.execute(delete(KeycloakFlow).where(KeycloakFlow.expires_at <= now()))
    if (db.scalar(select(func.count()).select_from(KeycloakFlow)) or 0) >= MAX_FLOWS:
        return RedirectResponse(with_status("/auth/login", "failed"), status_code=303)
    db.add(
        KeycloakFlow(
            id=digest(state),
            browser=digest(browser),
            policy=policy(settings),
            phase="auth",
            target=local_target(returnTo),
            nonce=nonce,
            verifier=verifier,
            expires_at=now() + timedelta(seconds=FLOW_SECONDS),
        )
    )
    db.commit()
    response = RedirectResponse(
        authorization_url(
            settings.keycloak_issuer,
            settings.keycloak_client_id,
            settings.public_url.rstrip("/"),
            state,
            nonce,
            verifier,
        ),
        status_code=303,
    )
    set_flow_cookie(response, settings, FLOW_COOKIE, browser)
    return response


@router.get("/callback")
def callback(
    request: Request,
    state: str = "",
    code: str = "",
    iss: str = "",
    db: Session = Depends(get_db),
):
    settings = config_for(request)
    browser = request.cookies.get(FLOW_COOKIE, "")
    flow = (
        take_flow(db, settings, state, browser, "auth")
        if len(state) == len(browser) == 43
        else None
    )
    db.commit()
    if flow is None:
        return RedirectResponse(with_status("/auth/login", "failed"), status_code=303)
    target = flow.target
    response = RedirectResponse(with_status("/auth/login", "failed"), status_code=303)
    response.delete_cookie(FLOW_COOKIE, path=COOKIE_PATH)
    if not 1 <= len(code) <= 2048 or (iss and iss != settings.keycloak_issuer):
        return response
    try:
        subject = subject_for_code(
            settings.keycloak_issuer,
            settings.keycloak_client_id,
            settings.keycloak_client_secret.get_secret_value(),
            settings.public_url.rstrip("/"),
            code,
            flow.nonce,
            flow.verifier,
        )
    except (httpx.HTTPError, jwt.PyJWTError, ValueError):
        return response
    binding = db.get(KeycloakBinding, (settings.keycloak_issuer, subject))
    if binding:
        user = db.get(User, binding.user_id)
        if user and user.verified:
            from .auth import create_session

            create_session(db, user, response)
            db.commit()
            response.headers["location"] = target
        return response
    proof = random_token()
    db.add(
        KeycloakFlow(
            id=digest(proof),
            browser=digest(proof),
            policy=policy(settings),
            phase="link",
            target=target,
            subject=subject,
            expires_at=now() + timedelta(seconds=FLOW_SECONDS),
        )
    )
    db.commit()
    response.headers["location"] = with_status("/auth/login", "link")
    set_flow_cookie(response, settings, LINK_COOKIE, proof)
    return response


def link_after_password(request: Request, response: Response, db: Session, user: User) -> None:
    settings = config_for(request)
    if request.headers.get("origin") != settings.public_url.rstrip("/"):
        fail("INVALID_ORIGIN", "Источник запроса не разрешён", 403)
    proof = request.cookies.get(LINK_COOKIE, "")
    flow = take_flow(db, settings, proof, proof, "link") if len(proof) == 43 else None
    if flow is None or not flow.subject:
        fail("KEYCLOAK_FLOW_EXPIRED", "Начните вход через Keycloak заново", 409)
    db.execute(
        insert(KeycloakBinding)
        .values(
            issuer=settings.keycloak_issuer,
            subject=flow.subject,
            user_id=user.id,
        )
        .on_conflict_do_nothing()
    )
    binding = db.get(KeycloakBinding, (settings.keycloak_issuer, flow.subject))
    if binding is None or binding.user_id != user.id:
        db.commit()
        fail("KEYCLOAK_LINK_CONFLICT", "Этот аккаунт уже связан с другой учётной записью", 409)
    response.delete_cookie(LINK_COOKIE, path=COOKIE_PATH)
