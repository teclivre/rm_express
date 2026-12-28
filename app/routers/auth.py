import re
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
    COOKIE_ACTIVE_PORTAL,
    COOKIE_IS_SUPER_ADMIN,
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
# Normalização de máscaras (remove pontos, barras, traços, espaços, parênteses)
# ---------------------------------------------------------------------------
def _apenas_numeros(valor: Optional[str]) -> Optional[str]:
    if not valor:
        return valor
    return re.sub(r'\D', '', valor)


def _normalizar_cnpj(cnpj: Optional[str]) -> Optional[str]:
    if not cnpj:
        return cnpj
    digitos = _apenas_numeros(cnpj)
    return digitos if len(digitos) == 14 else cnpj


def _normalizar_cpf(cpf: Optional[str]) -> Optional[str]:
    if not cpf:
        return cpf
    digitos = _apenas_numeros(cpf)
    return digitos if len(digitos) == 11 else cpf


def _normalizar_cep(cep: Optional[str]) -> Optional[str]:
    if not cep:
        return cep
    digitos = _apenas_numeros(cep)
    return digitos if len(digitos) == 8 else cep


def _normalizar_telefone(tel: Optional[str]) -> Optional[str]:
    if not tel:
        return tel
    return _apenas_numeros(tel)


# ---------------------------------------------------------------------------
# Helpers de sessão unificada para o Super Admin
# ---------------------------------------------------------------------------
def _set_session_cookies(response, usuario: Usuario, active_portal: str = "admin") -> None:
    """
    Define os cookies de sessão do(s) portal(is) a que o usuario tem acesso.

    - super_admin: recebe cookies de TODOS os portais (admin, empresa, profissional)
      + rm_active_portal + rm_is_super_admin=1, permitindo alternar livremente.
    - operacional / financeiro / comercial: apenas COOKIE_ADMIN.
    - empresa: apenas COOKIE_EMPRESA + rm_active_portal=empresa.
    - profissional: apenas COOKIE_PROFISSIONAL + rm_active_portal=profissional.

    Cookies residuais de portais não pertencentes ao usuário são removidos.
    """
    kwargs = dict(httponly=True, samesite="lax", secure=False)

    if usuario.role == RoleUsuario.super_admin:
        # O email que faz tudo: sessão em todos os portais
        response.set_cookie(key=COOKIE_ADMIN, value=usuario.email, **kwargs)
        response.set_cookie(key=COOKIE_EMPRESA, value=usuario.email, **kwargs)
        response.set_cookie(key=COOKIE_PROFISSIONAL, value=usuario.email, **kwargs)
        response.set_cookie(key=COOKIE_ACTIVE_PORTAL, value=active_portal, **kwargs)
        response.set_cookie(key=COOKIE_IS_SUPER_ADMIN, value="1", **kwargs)
    elif usuario.role in (RoleUsuario.operacional, RoleUsuario.financeiro, RoleUsuario.comercial):
        response.set_cookie(key=COOKIE_ADMIN, value=usuario.email, **kwargs)
        response.set_cookie(key=COOKIE_ACTIVE_PORTAL, value="admin", **kwargs)
        response.set_cookie(key=COOKIE_IS_SUPER_ADMIN, value="0", **kwargs)
        # Limpa conflitos residuais de outros portais
        response.delete_cookie(key=COOKIE_EMPRESA)
        response.delete_cookie(key=COOKIE_PROFISSIONAL)
    elif usuario.role == RoleUsuario.empresa:
        response.set_cookie(key=COOKIE_EMPRESA, value=usuario.email, **kwargs)
        response.set_cookie(key=COOKIE_ACTIVE_PORTAL, value="empresa", **kwargs)
        response.set_cookie(key=COOKIE_IS_SUPER_ADMIN, value="0", **kwargs)
        response.delete_cookie(key=COOKIE_ADMIN)
        response.delete_cookie(key=COOKIE_PROFISSIONAL)
    elif usuario.role == RoleUsuario.profissional:
        response.set_cookie(key=COOKIE_PROFISSIONAL, value=usuario.email, **kwargs)
        response.set_cookie(key=COOKIE_ACTIVE_PORTAL, value="profissional", **kwargs)
        response.set_cookie(key=COOKIE_IS_SUPER_ADMIN, value="0", **kwargs)
        response.delete_cookie(key=COOKIE_ADMIN)
        response.delete_cookie(key=COOKIE_EMPRESA)

        response.delete_cookie(key=COOKIE_PROFISSIONAL)
    elif usuario.role == RoleUsuario.empresa:
        response.set_cookie(key=COOKIE_EMPRESA, value=usuario.email, **kwargs)
        response.delete_cookie(key=COOKIE_ADMIN)
        response.delete_cookie(key=COOKIE_PROFISSIONAL)
    elif usuario.role == RoleUsuario.profissional:
        response.set_cookie(key=COOKIE_PROFISSIONAL, value=usuario.email, **kwargs)
        response.delete_cookie(key=COOKIE_ADMIN)
        response.delete_cookie(key=COOKIE_EMPRESA)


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

    is_htmx = request.headers.get("hx-request") == "true"

    if not usuario or not verify_password(senha, usuario.senha_hash):
        if is_htmx:
            return templates.TemplateResponse(
                request=request,
                name="partials/login_admin_form.html",
                context={"request": request, "erro_msg": "E-mail ou senha incorretos."},
            )
        return templates.TemplateResponse(
            request=request,
            name="login_admin.html",
            context={"request": request, "erro_msg": "E-mail ou senha incorretos."},
        )

    if usuario.role not in roles_gestao:
        if is_htmx:
            return templates.TemplateResponse(
                request=request,
                name="partials/login_admin_form.html",
                context={"request": request, "erro_msg": f"Esta conta é de {usuario.role.value}. Acesse o portal correspondente em /login."},
            )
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
    response = RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(COOKIE_ADMIN)
    response.delete_cookie(COOKIE_EMPRESA)
    response.delete_cookie(COOKIE_PROFISSIONAL)
    return response


# ---------------------------------------------------------------------------
# Empresa Login & Logout
# ---------------------------------------------------------------------------
@router.get("/empresa/login")
def login_empresa_page(request: Request, erro: Optional[str] = None, deslogado: Optional[str] = None):
    """Retorna página completa ou partial do formulário de login empresa."""
    if request.headers.get("hx-request"):
        return templates.TemplateResponse(
            request=request,
            name="partials/login_empresa_form.html",
            context={"request": request, "erro": erro, "deslogado": deslogado},
        )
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
        if request.headers.get("hx-request"):
            return templates.TemplateResponse(
                request=request,
                name="partials/login_empresa_form.html",
                context={"request": request, "erro_msg": "CNPJ/E-mail ou senha incorretos."},
            )
        return templates.TemplateResponse(
            request=request,
            name="login_empresa.html",
            context={"request": request, "erro_msg": "CNPJ/E-mail ou senha incorretos."},
        )

    # Permite acesso para role empresa OU super_admin
    if usuario.role != RoleUsuario.empresa and usuario.role != RoleUsuario.super_admin:
        link_admin = f'<a href="/admin/login" class="btn btn-sm btn-outline mt-2">Ir para Gestão Interna</a>'
        if request.headers.get("hx-request"):
            return templates.TemplateResponse(
                request=request,
                name="partials/login_empresa_form.html",
                context={
                    "request": request,
                    "erro_msg": f"Esta conta é de {usuario.role.value}. Acesse o portal correspondente.",
                    "extra_html": link_admin,
                },
            )
        return templates.TemplateResponse(
            request=request,
            name="login_empresa.html",
            context={
                "request": request,
                "erro_msg": f"Esta conta é de {usuario.role.value}. Acesse o portal correspondente em /login.",
            },
        )

    response = Response(status_code=200, headers={"HX-Redirect": "/empresa"})
    if not request.headers.get("hx-request"):
        response = RedirectResponse(url="/empresa", status_code=status.HTTP_303_SEE_OTHER)

    _set_session_cookies(response, usuario, active_portal="empresa")
    return response


@router.post("/empresa/logout")
def logout_empresa():
    response = RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(COOKIE_ADMIN)
    response.delete_cookie(COOKIE_EMPRESA)
    response.delete_cookie(COOKIE_PROFISSIONAL)
    return response


# ---------------------------------------------------------------------------
# Profissional Login & Logout
# ---------------------------------------------------------------------------
@router.get("/profissional/login")
def login_profissional_page(request: Request, erro: Optional[str] = None, deslogado: Optional[str] = None):
    """Retorna página completa ou partial do formulário de login profissional."""
    if request.headers.get("hx-request"):
        return templates.TemplateResponse(
            request=request,
            name="partials/login_profissional_form.html",
            context={"request": request, "erro": erro, "deslogado": deslogado},
        )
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
        if request.headers.get("hx-request"):
            return templates.TemplateResponse(
                request=request,
                name="partials/login_profissional_form.html",
                context={"request": request, "erro_msg": "CPF/E-mail ou senha incorretos."},
            )
        return templates.TemplateResponse(
            request=request,
            name="login_profissional.html",
            context={"request": request, "erro_msg": "CPF/E-mail ou senha incorretos."},
        )

    # Permite acesso para role profissional OU super_admin
    if usuario.role != RoleUsuario.profissional and usuario.role != RoleUsuario.super_admin:
        link_admin = f'<a href="/admin/login" class="btn btn-sm btn-outline mt-2">Ir para Gestão Interna</a>'
        if request.headers.get("hx-request"):
            return templates.TemplateResponse(
                request=request,
                name="partials/login_profissional_form.html",
                context={
                    "request": request,
                    "erro_msg": f"Esta conta é de {usuario.role.value}. Acesse o portal correspondente.",
                    "extra_html": link_admin,
                },
            )
        return templates.TemplateResponse(
            request=request,
            name="login_profissional.html",
            context={
                "request": request,
                "erro_msg": f"Esta conta é de {usuario.role.value}. Acesse o portal correspondente em /login.",
            },
        )

    response = Response(status_code=200, headers={"HX-Redirect": "/profissional"})
    if not request.headers.get("hx-request"):
        response = RedirectResponse(url="/profissional", status_code=status.HTTP_303_SEE_OTHER)

    _set_session_cookies(response, usuario, active_portal="profissional")
    return response


@router.post("/profissional/logout")
def logout_profissional():
    response = RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(COOKIE_ADMIN)
    response.delete_cookie(COOKIE_EMPRESA)
    response.delete_cookie(COOKIE_PROFISSIONAL)
    response.delete_cookie(COOKIE_ACTIVE_PORTAL)
    response.delete_cookie(COOKIE_IS_SUPER_ADMIN)
    return response


# ---------------------------------------------------------------------------
# Logout Geral
# ---------------------------------------------------------------------------
@router.post("/auth/switch-portal")
def switch_portal(
    request: Request,
    portal: str = Form(...),
):
    """
    Altera o portal ativo do super_admin sem fazer logout.
    Aceita: admin, empresa, profissional.
    """
    if portal not in ("admin", "empresa", "profissional"):
        raise HTTPException(status_code=400, detail="Portal inválido")

    response = RedirectResponse(url=f"/{portal}" if portal != "admin" else "/admin",
                                status_code=status.HTTP_303_SEE_OTHER)
    # Mantém cookies de sessão, apenas altera o active_portal
    response.set_cookie(key=COOKIE_ACTIVE_PORTAL, value=portal,
                        httponly=True, samesite="lax", secure=False)
    return response


@router.post("/auth/logout")
def logout_all():
    response = RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(COOKIE_ADMIN)
    response.delete_cookie(COOKIE_EMPRESA)
    response.delete_cookie(COOKIE_PROFISSIONAL)
    response.delete_cookie(COOKIE_ACTIVE_PORTAL)
    response.delete_cookie(COOKIE_IS_SUPER_ADMIN)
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
    cnpj: str = Form(...),
    razao_social: str = Form(...),
    nome_fantasia: Optional[str] = Form(None),
    telefone: Optional[str] = Form(None),
    cep: Optional[str] = Form(None),
    logradouro: Optional[str] = Form(None),
    bairro: Optional[str] = Form(None),
    cidade: Optional[str] = Form(None),
    uf: Optional[str] = Form(None),
    numero: Optional[str] = Form(None),
    complemento: Optional[str] = Form(None),
    endereco: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    email_clean = email.strip().lower()
    cnpj_raw = cnpj.strip()
    cnpj_clean = _normalizar_cnpj(cnpj_raw) or cnpj_raw

    # Normaliza máscaras antes de salvar
    telefone_clean = _normalizar_telefone(telefone)
    cep_clean = _normalizar_cep(cep)

    try:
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
            email=email_clean,
            senha_hash=pwd_context.hash(senha),
            role=RoleUsuario.empresa,
            ativo=True,
        )
        db.add(usuario)
        db.commit()
        db.refresh(usuario)

        # Monta endereço completo a partir dos campos estruturados
        endereco_completo = endereco
        if not endereco_completo and logradouro:
            partes = [logradouro.strip()]
            if numero:
                partes.append(f", {numero.strip()}")
            if complemento:
                partes.append(f" - {complemento.strip()}")
            if bairro:
                partes.append(f", {bairro.strip()}")
            if cidade:
                partes.append(f" - {cidade.strip()}")
            if uf:
                partes.append(f" - {uf.strip()}")
            if cep_clean:
                partes.append(f" - CEP: {cep_clean}")
            endereco_completo = "".join(partes)

        empresa = Empresa(
            usuario_id=usuario.id,
            razao_social=razao_social.strip(),
            cnpj=cnpj_clean,
            nome_fantasia=nome_fantasia.strip() if nome_fantasia else None,
            telefone=telefone_clean,
            endereco=endereco_completo.strip() if endereco_completo else None,
            cep=cep_clean,
            logradouro=logradouro.strip() if logradouro else None,
            bairro=bairro.strip() if bairro else None,
            cidade=cidade.strip() if cidade else None,
            uf=uf.strip() if uf else None,
            numero=numero.strip() if numero else None,
            complemento=complemento.strip() if complemento else None,
            status_aprovacao="pendente",
        )
        db.add(empresa)
        db.commit()

        registrar_auditoria(db, usuario.id, "CADASTRAR_EMPRESA", "Empresa", empresa.id, "Empresa cadastrada")

        return RedirectResponse(url="/empresa/login?cadastro=sucesso", status_code=status.HTTP_303_SEE_OTHER)
    except Exception as e:
        db.rollback()
        return templates.TemplateResponse(
            request=request,
            name="partials/popup_erro_cadastro.html",
            context={
                "request": request,
                "erro_msg": f"Erro ao cadastrar empresa: {str(e)}",
                "url_voltar": "/cadastro/empresa",
            },
        )


@router.post("/cadastro/profissional")
def cadastro_profissional(
    request: Request,
    email: str = Form(...),
    senha: str = Form(...),
    cpf: str = Form(...),
    nome_completo: str = Form(...),
    telefone: Optional[str] = Form(None),
    cep: Optional[str] = Form(None),
    logradouro: Optional[str] = Form(None),
    bairro: Optional[str] = Form(None),
    cidade: Optional[str] = Form(None),
    uf: Optional[str] = Form(None),
    numero: Optional[str] = Form(None),
    complemento: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    email_clean = email.strip().lower()
    cpf_raw = cpf.strip()
    cpf_clean = _normalizar_cpf(cpf_raw) or cpf_raw

    # Normaliza máscaras antes de salvar
    telefone_clean = _normalizar_telefone(telefone)
    cep_clean = _normalizar_cep(cep)

    try:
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
            email=email_clean,
            senha_hash=pwd_context.hash(senha),
            role=RoleUsuario.profissional,
            ativo=True,
        )
        db.add(usuario)
        db.commit()
        db.refresh(usuario)

        # Monta endereço completo a partir dos campos estruturados
        endereco_completo = None
        if logradouro:
            partes = [logradouro.strip()]
            if numero:
                partes.append(f", {numero.strip()}")
            if complemento:
                partes.append(f" - {complemento.strip()}")
            if bairro:
                partes.append(f", {bairro.strip()}")
            if cidade:
                partes.append(f" - {cidade.strip()}")
            if uf:
                partes.append(f" - {uf.strip()}")
            if cep_clean:
                partes.append(f" - CEP: {cep_clean}")
            endereco_completo = "".join(partes)

        profissional = Profissional(
            usuario_id=usuario.id,
            nome_completo=nome_completo.strip(),
            cpf=cpf_clean,
            telefone=telefone_clean,
            cep=cep_clean,
            logradouro=logradouro.strip() if logradouro else None,
            bairro=bairro.strip() if bairro else None,
            cidade=cidade.strip() if cidade else None,
            uf=uf.strip() if uf else None,
            numero=numero.strip() if numero else None,
            complemento=complemento.strip() if complemento else None,
            endereco=endereco_completo.strip() if endereco_completo else None,
            status_aprovacao="pendente_docs",
        )
        db.add(profissional)
        db.commit()

        registrar_auditoria(db, usuario.id, "CADASTRAR_PROFISSIONAL", "Profissional", profissional.id, "Profissional cadastrado")

        return RedirectResponse(url="/profissional/login?cadastro=sucesso", status_code=status.HTTP_303_SEE_OTHER)
    except Exception as e:
        db.rollback()
        return templates.TemplateResponse(
            request=request,
            name="partials/popup_erro_cadastro.html",
            context={
                "request": request,
                "erro_msg": f"Erro ao cadastrar profissional: {str(e)}",
                "url_voltar": "/cadastro/profissional",
            },
        )