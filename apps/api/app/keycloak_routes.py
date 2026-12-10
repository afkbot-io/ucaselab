"""Вход через Keycloak и привязка существующего аккаунта по локальному паролю."""

from datetime import timedelta

import httpx
import jwt
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .auth import create_session
from .config import Settings, settings
from .db import get_db
from .keycloak import FLOW_SECONDS, ServiceAccessDenied, authorization_url, random_token, subject_for_code
from .models import KeycloakBinding, KeycloakFlow, User, now
from .security import digest, fail

router = APIRouter(prefix="/api/auth/keycloak", tags=["Authentication"])
FLOW_COOKIE, LINK_COOKIE = "tc_keycloak_flow", "tc_keycloak_link"
COOKIE_PATH = "/api/auth"
MAX_FLOWS = 1000


def config_for() -> Settings:
    config = settings()
    if not config.keycloak_issuer:
        fail("KEYCLOAK_DISABLED", "Вход через Keycloak отключён", 404)
    return config


def policy(config: Settings) -> str:
    return digest(
        "\n".join(
            (
                config.keycloak_issuer,
                config.keycloak_client_id,
                config.public_url,
                config.keycloak_access_role,
            )
        )
    )


def set_cookie(response: Response, config: Settings, name: str, value: str) -> None:
    response.set_cookie(
        name,
        value,
        max_age=FLOW_SECONDS,
        secure=config.cookie_secure,
        httponly=True,
        samesite="lax",
        path=COOKIE_PATH,
    )


def redirect(location: str) -> RedirectResponse:
    return RedirectResponse(
        location,
        status_code=303,
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
        },
    )


def consume_flow(db: Session, config: Settings, state: str, browser: str, phase: str):
    if len(state) != 43 or len(browser) != 43:
        return None
    return db.execute(
        delete(KeycloakFlow)
        .where(
            KeycloakFlow.id == digest(state),
            KeycloakFlow.browser == digest(browser),
            KeycloakFlow.phase == phase,
            KeycloakFlow.policy == policy(config),
            KeycloakFlow.expires_at > now(),
        )
        .returning(KeycloakFlow.nonce, KeycloakFlow.verifier, KeycloakFlow.subject)
    ).one_or_none()


@router.get("/login")
def start_login(db: Session = Depends(get_db)):
    config = config_for()
    db.execute(select(func.pg_advisory_xact_lock(917604722)))
    db.execute(delete(KeycloakFlow).where(KeycloakFlow.expires_at <= now()))
    if (db.scalar(select(func.count()).select_from(KeycloakFlow)) or 0) >= MAX_FLOWS:
        return redirect("/auth/login?keycloak=failed")
    state, nonce, verifier, browser = (random_token() for _ in range(4))
    db.add(
        KeycloakFlow(
            id=digest(state),
            browser=digest(browser),
            policy=policy(config),
            phase="auth",
            nonce=nonce,
            verifier=verifier,
            expires_at=now() + timedelta(seconds=FLOW_SECONDS),
        )
    )
    db.commit()
    response = redirect(
        authorization_url(
            config.keycloak_issuer,
            config.keycloak_client_id,
            config.public_url.rstrip("/"),
            state,
            nonce,
            verifier,
        )
    )
    response.delete_cookie(LINK_COOKIE, path=COOKIE_PATH)
    set_cookie(response, config, FLOW_COOKIE, browser)
    return response


@router.get("/callback")
def callback(request: Request, state: str = "", code: str = "", iss: str = "", db: Session = Depends(get_db)):
    config = config_for()
    flow = consume_flow(db, config, state, request.cookies.get(FLOW_COOKIE, ""), "auth")
    db.commit()
    response = redirect("/auth/login?keycloak=failed")
    response.delete_cookie(FLOW_COOKIE, path=COOKIE_PATH)
    if flow is None or not 1 <= len(code) <= 2048 or (iss and iss != config.keycloak_issuer):
        return response
    try:
        subject = subject_for_code(
            config.keycloak_issuer,
            config.keycloak_client_id,
            config.keycloak_client_secret.get_secret_value(),
            config.public_url.rstrip("/"),
            code,
            flow.nonce,
            flow.verifier,
            config.keycloak_access_role,
        )
    except ServiceAccessDenied:
        response.headers["location"] = "/auth/login?keycloak=denied"
        return response
    except (httpx.HTTPError, jwt.PyJWTError, ValueError):
        return response
    binding = db.get(KeycloakBinding, (config.keycloak_issuer, subject))
    if binding:
        user = db.get(User, binding.user_id)
        if user and user.verified:
            create_session(db, user, response)
            db.commit()
            response.headers["location"] = "/"
        return response
    proof = random_token()
    db.add(
        KeycloakFlow(
            id=digest(proof),
            browser=digest(proof),
            policy=policy(config),
            phase="link",
            subject=subject,
            expires_at=now() + timedelta(seconds=FLOW_SECONDS),
        )
    )
    db.commit()
    set_cookie(response, config, LINK_COOKIE, proof)
    response.headers["location"] = "/auth/login?keycloak=link"
    return response


def link_after_password(request: Request, response: Response, db: Session, user: User) -> None:
    """Привязывает подтверждённую личность к вошедшему локальному аккаунту."""
    config = config_for()
    proof = request.cookies.get(LINK_COOKIE, "")
    flow = consume_flow(db, config, proof, proof, "link")
    if flow is None or not flow.subject:
        fail("KEYCLOAK_LINK_EXPIRED", "Начните вход через Keycloak заново", 409)
    db.execute(
        insert(KeycloakBinding)
        .values(issuer=config.keycloak_issuer, subject=flow.subject, user_id=user.id)
        .on_conflict_do_nothing()
    )
    binding = db.get(KeycloakBinding, (config.keycloak_issuer, flow.subject))
    if binding is None or binding.user_id != user.id:
        db.commit()
        fail("KEYCLOAK_LINK_CONFLICT", "Эта учётная запись уже связана с другим аккаунтом", 409)
    response.delete_cookie(LINK_COOKIE, path=COOKIE_PATH)
