from typing import Optional
from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from passlib.context import CryptContext

from app.database import get_db
from app.models import Usuario, Empresa, Profissional, RoleUsuario
from app.dependencies import (
    COOKIE_ADMIN,
    COOKIE_EMPRESA,
    COOKIE_PROFISSIONAL,
    get_current_admin,
    get_current_empresa,
    get_current_profissional,
    registrar_auditoria,
)

router = APIRouter(tags=["Autenticação"])
templates = Jinja2Templates(directory="app/templates")
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)


# ---------------------------------------------------------------------------
# Helpers de sessão unificada para o Super Admin
# ---------------------------------------------------------------------------
def _set_session_cookies(response, usuario: Usuario) -> None:
    """
    Define os cookies de sessão do(s) portal(is) a que o usuario tem acesso.

    Usuarios comuns recebem apenas o cookie do portal ao qual pertencem.
    O super_admin eh "o email que faz tudo": ao logar em qualquer portal,
    recebe os cookies de sessao de TODOS os portais (Gestao, Empresa e
    Profissional), podendo navegar livremente por qualquer area com um
    unico login.
    """
    kwargs = dict(httponly=True, samesite="lax", secure=False)
    if usuario.role == RoleUsuario.super_admin:
        response.set_cookie(key=COOKIE_ADMIN, value=usuario.email, **kwargs)
        response.set_cookie(key=COOKIE_EMPRESA, value=usuario.email, **kwargs)
        response.set_cookie(key=COOKIE_PROFISSIONAL, value=usuario.email, **kwargs)
    elif usuario.role in (RoleUsuario.super_admin, RoleUsuario.operacional, RoleUsuario.financeiro, RoleUsuario.comercial):
        response.set_cookie(key=COOKIE_ADMIN, value=usuario.email, **kwargs)
    elif usuario.role == RoleUsuario.empresa:
        response.set_cookie(key=COOKIE_EMPRESA, value=usuario.email, **kwargs)
    elif usuario.role == RoleUsuario.profissional:
        response.set_cookie(key=COOKIE_PROFISSIONAL, value=usuario.email, **kwargs)


# ---------------------------------------------------------------------------
# Gestão / Admin Login & Logout
# ---------------------------------------------------------------------------
@router.get("/admin/login")
def login_admin_page(request: Request, erro: Optional[str] = None, deslogado: Optional[str] = None):
    return templates.TemplateResponse(
        request=request,
        name="login_admin.html",
        context={"request": request, "erro": erro, "deslogado": deslogado},
    )


@router.post("/admin/login")
def login_admin(
    request: Request,
    email: str = Form(...),
    senha: str = Form(...),
    db: Session = Depends(get_db),
):
    usuario = db.query(Usuario).filter(Usuario.email == email.strip(), Usuario.ativo == True).first()  # noqa: E712
    roles_gestao = [RoleUsuario.super_admin, RoleUsuario.operacional, RoleUsuario.financeiro, RoleUsuario.comercial]

    if not usuario or not verify_password(senha, usuario.senha_hash):
        return templates.TemplateResponse(
            request=request,
            name="login_admin.html",
            context={"request": request, "erro_msg": "E-mail ou senha incorretos."},
        )

    if usuario.role not in roles_gestao:
        return templates.TemplateResponse(
            request=request,
            name="login_admin.html",
            context={"request": request, "erro_msg": f"Esta conta é de {usuario.role.value}. Acesse o portal correspondente em /login."},
        )

    response = Response(status_code=200, headers={"HX-Redirect": "/admin"})
    if not request.headers.get("hx-request"):
        response = RedirectResponse(url="/admin", status_code=status.HTTP_303_SEE_OTHER)

    _set_session_cookies(response, usuario)
    return response


@router.post("/admin/logout")
def logout_admin():
    response = RedirectResponse(url="/admin/login?deslogado=1", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(COOKIE_ADMIN)
    response.delete_cookie(COOKIE_EMPRESA)
    response.delete_cookie(COOKIE_PROFISSIONAL)
    return response


# ---------------------------------------------------------------------------
# Empresa Login & Logout
# ---------------------------------------------------------------------------
@router.get("/empresa/login")
def login_empresa_page(request: Request, erro: Optional[str] = None, deslogado: Optional[str] = None):
    return templates.TemplateResponse(
        request=request,
        name="login_empresa.html",
        context={"request": request, "erro": erro, "deslogado": deslogado},
    )


@router.post("/empresa/login")
def login_empresa(
    request: Request,
    login_id: str = Form(...),  # E-mail ou CNPJ
    senha: str = Form(...),
    db: Session = Depends(get_db),
):
    login_clean = login_id.strip()
    usuario = None

    # Tenta por E-mail
    usuario = db.query(Usuario).filter(Usuario.email == login_clean, Usuario.ativo == True).first()  # noqa: E712
    if not usuario:
        # Tenta por CNPJ de empresa
        empresa = db.query(Empresa).filter(Empresa.cnpj == login_clean).first()
        if empresa:
            usuario = empresa.usuario

    if not usuario or not verify_password(senha, usuario.senha_hash):
        return templates.TemplateResponse(
            request=request,
            name="login_empresa.html",
            context={"request": request, "erro_msg": "CNPJ/E-mail ou senha incorretos."},
        )

    # Permite acesso para role empresa OU super_admin
    if usuario.role != RoleUsuario.empresa and usuario.role != RoleUsuario.super_admin:
        return templates.TemplateResponse(
            request=request,
            name="login_empresa.html",
            context={
                "request": request,
                "erro_msg": f"Esta conta pertence à Gestão ({usuario.role.value}). Acesse o portal de Gestão em /admin/login."
            },
        )

    response = Response(status_code=200, headers={"HX-Redirect": "/empresa"})
    if not request.headers.get("hx-request"):
        response = RedirectResponse(url="/empresa", status_code=status.HTTP_303_SEE_OTHER)

    _set_session_cookies(response, usuario)
    return response


@router.post("/empresa/logout")
def logout_empresa():
    response = RedirectResponse(url="/empresa/login?deslogado=1", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(COOKIE_ADMIN)
    response.delete_cookie(COOKIE_EMPRESA)
    response.delete_cookie(COOKIE_PROFISSIONAL)
    return response


# ---------------------------------------------------------------------------
# Profissional Login & Logout
# ---------------------------------------------------------------------------
@router.get("/profissional/login")
def login_profissional_page(request: Request, erro: Optional[str] = None, deslogado: Optional[str] = None):
    return templates.TemplateResponse(
        request=request,
        name="login_profissional.html",
        context={"request": request, "erro": erro, "deslogado": deslogado},
    )


@router.post("/profissional/login")
def login_profissional(
    request: Request,
    login_id: str = Form(...),  # E-mail ou CPF
    senha: str = Form(...),
    db: Session = Depends(get_db),
):
    login_clean = login_id.strip()
    usuario = None

    # Tenta por E-mail
    usuario = db.query(Usuario).filter(Usuario.email == login_clean, Usuario.ativo == True).first()  # noqa: E712
    if not usuario:
        # Tenta por CPF do profissional
        prof = db.query(Profissional).filter(Profissional.cpf == login_clean).first()
        if prof:
            usuario = prof.usuario

    if not usuario or not verify_password(senha, usuario.senha_hash):
        return templates.TemplateResponse(
            request=request,
            name="login_profissional.html",
            context={"request": request, "erro_msg": "CPF/E-mail ou senha incorretos."},
        )

    # Permite acesso para role profissional OU super_admin
    if usuario.role != RoleUsuario.profissional and usuario.role != RoleUsuario.super_admin:
        return templates.TemplateResponse(
            request=request,
            name="login_profissional.html",
            context={
                "request": request,
                "erro_msg": f"Esta conta pertence à Gestão ({usuario.role.value}). Acesse o portal de Gestão em /admin/login."
            },
        )

    response = Response(status_code=200, headers={"HX-Redirect": "/profissional"})
    if not request.headers.get("hx-request"):
        response = RedirectResponse(url="/profissional", status_code=status.HTTP_303_SEE_OTHER)

    _set_session_cookies(response, usuario)
    return response


@router.post("/profissional/logout")
def logout_profissional():
    response = RedirectResponse(url="/profissional/login?deslogado=1", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(COOKIE_ADMIN)
    response.delete_cookie(COOKIE_EMPRESA)
    response.delete_cookie(COOKIE_PROFISSIONAL)
    return response


# ---------------------------------------------------------------------------
# Logout Geral
# ---------------------------------------------------------------------------
@router.post("/auth/logout")
def logout_all():
    response = RedirectResponse(url="/login?deslogado=1", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(COOKIE_ADMIN)
    response.delete_cookie(COOKIE_EMPRESA)
    response.delete_cookie(COOKIE_PROFISSIONAL)
    return response


# ---------------------------------------------------------------------------
# Cadastro / Registro
# ---------------------------------------------------------------------------
@router.get("/cadastro")
def cadastro_hub(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="cadastro_hub.html",
        context={"request": request},
    )


@router.get("/cadastro/empresa")
def cadastro_empresa_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="cadastro_empresa.html",
        context={"request": request},
    )


@router.get("/cadastro/profissional")
def cadastro_profissional_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="cadastro_profissional.html",
        context={"request": request},
    )


@router.post("/cadastro/empresa")
def cadastro_empresa(
    request: Request,
    email: str = Form(...),
    senha: str = Form(...),
    razao_social: str = Form(...),
    cnpj: str = Form(...),
    nome_fantasia: Optional[str] = Form(None),
    telefone: Optional[str] = Form(None),
    endereco: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    email_clean = email.strip()
    cnpj_clean = cnpj.strip()

    if db.query(Usuario).filter(Usuario.email == email_clean).first():
        return templates.TemplateResponse(
            request=request,
            name="partials/popup_erro_cadastro.html",
            context={
                "request": request,
                "erro_msg": f"Já existe um cadastro com o e-mail <strong>{email_clean}</strong>.",
                "url_voltar": "/cadastro/empresa",
            },
        )
    if db.query(Empresa).filter(Empresa.cnpj == cnpj_clean).first():
        return templates.TemplateResponse(
            request=request,
            name="partials/popup_erro_cadastro.html",
            context={
                "request": request,
                "erro_msg": f"Já existe um cadastro com o CNPJ <strong>{cnpj_clean}</strong>.",
                "url_voltar": "/cadastro/empresa",
            },
        )

    usuario = Usuario(
        email=email.strip(),
        senha_hash=pwd_context.hash(senha),
        role=RoleUsuario.empresa,
        ativo=True,
    )
    db.add(usuario)
    db.commit()
    db.refresh(usuario)

    empresa = Empresa(
        usuario_id=usuario.id,
        razao_social=razao_social.strip(),
        cnpj=cnpj.strip(),
        nome_fantasia=nome_fantasia.strip() if nome_fantasia else None,
        telefone=telefone.strip() if telefone else None,
        endereco=endereco.strip() if endereco else None,
        status_aprovacao="pendente",
    )
    db.add(empresa)
    db.commit()

    registrar_auditoria(db, usuario.id, "CADASTRAR_EMPRESA", "Empresa", empresa.id, "Empresa cadastrada")

    return RedirectResponse(url="/empresa/login?cadastro=sucesso", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/cadastro/profissional")
def cadastro_profissional(
    request: Request,
    email: str = Form(...),
    senha: str = Form(...),
    nome_completo: str = Form(...),
    cpf: str = Form(...),
    telefone: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    email_clean = email.strip()
    cpf_clean = cpf.strip()

    if db.query(Usuario).filter(Usuario.email == email_clean).first():
        return templates.TemplateResponse(
            request=request,
            name="partials/popup_erro_cadastro.html",
            context={
                "request": request,
                "erro_msg": f"Já existe um cadastro com o e-mail <strong>{email_clean}</strong>.",
                "url_voltar": "/cadastro/profissional",
            },
        )
    if db.query(Profissional).filter(Profissional.cpf == cpf_clean).first():
        return templates.TemplateResponse(
            request=request,
            name="partials/popup_erro_cadastro.html",
            context={
                "request": request,
                "erro_msg": f"Já existe um cadastro com o CPF <strong>{cpf_clean}</strong>.",
                "url_voltar": "/cadastro/profissional",
            },
        )

    usuario = Usuario(
        email=email.strip(),
        senha_hash=pwd_context.hash(senha),
        role=RoleUsuario.profissional,
        ativo=True,
    )
    db.add(usuario)
    db.commit()
    db.refresh(usuario)

    profissional = Profissional(
        usuario_id=usuario.id,
        nome_completo=nome_completo.strip(),
        cpf=cpf.strip(),
        telefone=telefone.strip() if telefone else None,
        status_aprovacao="pendente_docs",
    )
    db.add(profissional)
    db.commit()

    registrar_auditoria(db, usuario.id, "CADASTRAR_PROFISSIONAL", "Profissional", profissional.id, "Profissional cadastrado")

    return RedirectResponse(url="/profissional/login?cadastro=sucesso", status_code=status.HTTP_303_SEE_OTHER)