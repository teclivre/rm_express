from contextlib import asynccontextmanager
from typing import Optional
import json
import re
from sqlalchemy import func
from sqlalchemy.orm import Session
from fastapi import FastAPI, Request, Depends, status
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.database import engine, get_db, migrar_schema_sqlite
from app.models import Base, Usuario, Empresa, Vaga, RoleUsuario
import app.models  # noqa: F401
from app.routers import auth, admin, empresa, profissional, enderecos
from app.dependencies import (
    get_current_empresa_required,
    get_current_profissional_required,
    RedirectException,
    exigir_roles_html,
)

templates = Jinja2Templates(directory="app/templates")


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    migrar_schema_sqlite(engine)
    yield


app = FastAPI(
    title="RM Express",
    description="MVP Marketplace B2B de Mão de Obra Sob Demanda - RM Facilities",
    version="0.1.0",
    lifespan=lifespan,
)


def from_json_filter(val):
    """Filtro Jinja para fazer parse de string JSON."""
    if val:
        try:
            return json.loads(val)
        except Exception:
            return []
    return []


def formatar_cpf(val):
    """Formata CPF (11 dígitos) para 000.000.000-00."""
    if not val:
        return ""
    d = re.sub(r"\D", "", str(val))
    if len(d) == 11:
        return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}"
    return val


def formatar_cep(val):
    """Formata CEP (8 dígitos) para 00000-000."""
    if not val:
        return ""
    d = re.sub(r"\D", "", str(val))
    if len(d) == 8:
        return f"{d[:5]}-{d[5:]}"
    return val


def get_item(d, key):
    """Função global Jinja para acessar item de dicionário por chave."""
    if isinstance(d, dict):
        return d.get(key)
    return None


templates.env.filters["from_json"] = from_json_filter
templates.env.filters["formatar_cpf"] = formatar_cpf
templates.env.filters["formatar_cep"] = formatar_cep
templates.env.globals["get_item"] = get_item


@app.exception_handler(RedirectException)
async def redirect_exception_handler(request: Request, exc: RedirectException):
    return RedirectResponse(url=exc.url, status_code=status.HTTP_303_SEE_OTHER)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/")
def home(request: Request):
    return templates.TemplateResponse(request=request, name="cadastro_hub.html", context={"request": request})


@app.get("/login")
def login_hub(request: Request, deslogado: Optional[str] = None):
    return templates.TemplateResponse(request=request, name="login_hub.html", context={"request": request, "deslogado": deslogado})


@app.get("/empresa")
def empresa_page(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
):
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
    if not empresa and usuario.role == RoleUsuario.super_admin:
        empresa = db.query(Empresa).first()
    empresa_pendente = empresa is not None and empresa.status_aprovacao != "aprovada"

    _COOKIE_ABA = "rm_empresa_aba"
    _STATUS_POR_TAB = {"todas": None, "abertas": "aberta", "andamento": "aceita", "concluidas": "finalizada", "canceladas": "cancelada"}
    _MAP_TAB_STATUS = {"todas": None, "abertas": "aberta", "andamento": "aceita", "concluidas": "finalizada", "canceladas": "cancelada"}
    _STATUS_KPI = {"aberta": "abertas", "aceita": "andamento", "finalizada": "concluidas", "cancelada": "canceladas"}

    aba_cookie = request.cookies.get(_COOKIE_ABA)
    tab_atual = aba_cookie if aba_cookie in _STATUS_POR_TAB else "abertas"
    status_filtro = _MAP_TAB_STATUS.get(tab_atual, "aberta")

    kpis = {"abertas": 0, "andamento": 0, "concluidas": 0, "canceladas": 0}
    if empresa:
        for status, qtd in db.query(Vaga.status, func.count(Vaga.id)).filter(Vaga.empresa_id == empresa.id).group_by(Vaga.status).all():
            chave = _STATUS_KPI.get(status)
            if chave:
                kpis[chave] = int(qtd)

    return templates.TemplateResponse(
        request=request,
        name="empresa_dashboard.html",
        context={
            "request": request,
            "usuario": usuario,
            "empresa": empresa,
            "empresa_pendente": empresa_pendente,
            "tab_atual": tab_atual,
            "status_filtro": status_filtro,
            "kpis": kpis,
        },
    )


@app.get("/profissional")
def profissional_page(
    request: Request,
    usuario: Usuario = Depends(exigir_roles_html([RoleUsuario.profissional])),
):
    return templates.TemplateResponse(
        request=request,
        name="profissional_dashboard.html",
        context={"request": request, "usuario": usuario},
    )


# Registra routers da API, Autenticação e Endereços
app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(empresa.router)
app.include_router(profissional.router)
app.include_router(enderecos.router)


# Monta arquivos estáticos
app.mount("/static", StaticFiles(directory="app/static"), name="static")
