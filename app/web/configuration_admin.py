"""Minimal authenticated administration for DB-managed product configuration."""

import hashlib
import hmac
import json
from ipaddress import ip_address
from pathlib import Path

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import HTMLResponse

from app.configuration import (
    BOOTSTRAP_FIELDS,
    ConfigurationConflict,
    managed_configuration,
)
from app.product_configuration import ProductConfiguration

COOKIE = "frog_configuration_session"


def _same_origin(request: Request) -> bool:
    return request.headers.get("origin") == str(request.base_url).rstrip("/")


async def _read_json(request: Request, limit: int):
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > limit:
            raise HTTPException(413, "Administrative request too large")
    try:
        return json.loads(body)
    except ValueError:
        raise HTTPException(422, "Administrative request must contain valid JSON") from None


def require_configuration_admin(config_path: Path, request: Request) -> None:
    if not managed_configuration(config_path):
        try:
            if request.client is not None and ip_address(request.client.host).is_loopback:
                return
        except ValueError:
            pass
        raise HTTPException(403, "Legacy configuration administration is local-only; enable managed configuration")
    product = ProductConfiguration(config_path)
    try:
        token = product.admin_token()
        authorization = request.headers.get("authorization", "")
        if authorization.startswith("Bearer ") and hmac.compare_digest(authorization[7:].encode(), token.encode()):
            return
        cookie = request.cookies.get(COOKIE)
        if cookie:
            try:
                session = json.loads(product.cipher.decrypt(cookie.encode(), ttl=3600))
                if isinstance(session, dict) and session.get("purpose") == "configuration-admin" and isinstance(session.get("admin_digest"), str) and hmac.compare_digest(
                    session.get("admin_digest", ""), hashlib.sha256(token.encode()).hexdigest(),
                ):
                    if request.method not in {"GET", "HEAD", "OPTIONS"} and not _same_origin(request):
                        raise HTTPException(403, "Configuration changes require the same origin")
                    return
            except (InvalidToken, ValueError, UnicodeError):
                pass
    finally:
        product.close()
    raise HTTPException(401, "Configuration administrator authentication required")


def configuration_admin_router(config_path: Path) -> APIRouter:
    router = APIRouter()

    @router.get("/admin/login", response_class=HTMLResponse)
    def login_page(request: Request):
        destination = request.query_params.get("next", "/setup")
        if destination not in {"/runs", "/repositories", "/setup", "/docs"}:
            destination = "/setup"
        return ('<!doctype html><html lang="es"><meta charset="utf-8"><title>Administrar Frog</title>'
                '<style>body{font:17px system-ui;max-width:42rem;margin:5rem auto}input,button{padding:.8rem;margin:.5rem}</style>'
                '<h1>Administrar Frog</h1><p>Introduce la credencial administrativa de esta instalación. '
                'En local está en el archivo protegido <code>data/admin-token</code> del directorio de datos. '
                'En Docker, consulta la guía del despliegue para leerlo sin imprimirlo en los logs del servidor.</p>'
                '<form id="login"><label>Credencial <input type="password" id="token" autocomplete="current-password" required></label>'
                '<button>Entrar</button></form><p id="message" role="alert"></p>'
                '<script>document.getElementById("login").onsubmit=async e=>{e.preventDefault();'
                'const input=document.getElementById("token");const response=await fetch("/api/admin/login",'
                '{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({token:input.value})});'
                'input.value="";if(response.ok){location.href=' + json.dumps(destination) + ';}else{document.getElementById("message").textContent="Credencial incorrecta o sesión no disponible.";}};</script></html>')

    @router.post("/api/admin/login")
    async def login(request: Request, response: Response):
        if request.headers.get("origin") is not None and not _same_origin(request):
            raise HTTPException(403, "Login requires the same origin")
        payload = await _read_json(request, 4096)
        supplied = payload.get("token") if isinstance(payload, dict) else None
        product = ProductConfiguration(config_path)
        try:
            token = product.admin_token()
            if not isinstance(supplied, str) or not hmac.compare_digest(supplied.encode(), token.encode()):
                raise HTTPException(401, "Invalid configuration administrator credential")
            session = product.cipher.encrypt(json.dumps({
                "purpose": "configuration-admin", "admin_digest": hashlib.sha256(token.encode()).hexdigest(),
            }).encode()).decode()
            response.set_cookie(COOKIE, session, max_age=3600, httponly=True,
                                secure=request.url.scheme == "https", samesite="strict")
            response.headers["Cache-Control"] = "no-store"
            return {"authenticated": True, "expires_in": 3600}
        finally:
            product.close()

    @router.post("/api/admin/logout")
    def logout(request: Request, response: Response):
        require_configuration_admin(config_path, request)
        response.delete_cookie(COOKIE)
        return {"authenticated": False}

    @router.get("/api/setup/managed")
    def describe(request: Request):
        require_configuration_admin(config_path, request)
        product = ProductConfiguration(config_path)
        try:
            return product.describe()
        finally:
            product.close()

    @router.get("/api/setup/configuration")
    def editable_configuration(request: Request):
        require_configuration_admin(config_path, request)
        product = ProductConfiguration(config_path)
        try:
            return product.editable_snapshot()
        finally:
            product.close()

    @router.put("/api/setup/configuration")
    async def save_configuration(request: Request):
        require_configuration_admin(config_path, request)
        payload = await _read_json(request, 2 * 1024 * 1024)
        if not isinstance(payload, dict):
            raise HTTPException(422, "Configuration must be an object")
        revision = request.headers.get("if-match")
        if revision is None or not revision.isdecimal():
            raise HTTPException(428, "Provide the revision from GET configuration in If-Match")
        product = ProductConfiguration(config_path)
        try:
            product.save(payload, {}, expected_revision=int(revision))
            return product.describe()
        except ConfigurationConflict:
            raise HTTPException(409, "Configuration changed; reload before saving") from None
        except (TypeError, ValueError, OSError):
            raise HTTPException(422, "Invalid configuration; no changes saved") from None
        finally:
            product.close()

    @router.put("/api/setup/credentials/{name}")
    async def edit_credential(name: str, request: Request):
        require_configuration_admin(config_path, request)
        payload = await _read_json(request, 32768)
        if not isinstance(payload, dict) or set(payload) != {"value"}:
            raise HTTPException(422, "Provide value, or null for explicit deletion")
        product = ProductConfiguration(config_path)
        try:
            configuration = {k: v for k, v in product.editable_configuration().items() if k not in BOOTSTRAP_FIELDS}
            product.save(configuration, {name: payload["value"]})
            return product.describe()
        except ConfigurationConflict:
            raise HTTPException(409, "Configuration changed; reload before saving") from None
        except (TypeError, ValueError):
            raise HTTPException(422, "Invalid credential or configuration; no changes saved") from None
        finally:
            product.close()

    return router
