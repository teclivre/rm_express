from typing import Optional, List, Generator, Union
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models import Usuario, RoleUsuario, AuditLog, Empresa, Profissional

# ---------------------------------------------------------------------------
# Nomes de Cookies isolados por Portal
# ---------------------------------------------------------------------------
COOKIE_ADMIN = "rm_admin_session"
COOKIE_EMPRESA = "rm_empresa_session"
COOKIE_PROFISSIONAL = "rm_prof_session"
COOKIE_ACTIVE_PORTAL = "rm_active_portal"  # admin | empresa | profissional
COOKIE_IS_SUPER_ADMIN = "rm_is_super_admin"  # "1" quando super_admin


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


class RedirectException(Exception):
    """Excecao para redirecionamento em rotas HTML protegidas."""

    def __init__(self, url: str):
        self.url = url
        super().__init__(url)


# ---------------------------------------------------------------------------
# Auditoria
# ---------------------------------------------------------------------------
def registrar_auditoria(
    db: Session,
    usuario_id: Optional[int],
    acao: str,
    entidade: str,
    entidade_id: int,
    detalhes: Optional[str] = "",
) -> AuditLog:
    log = AuditLog(
        usuario_id=usuario_id,
        acao=acao,
        entidade=entidade,
        entidade_id=entidade_id,
        detalhes=detalhes,
    )
    db.add(log)
    db.commit()
    db.refresh(log)
    return log


# ---------------------------------------------------------------------------
# Guards de Sessão Isolados por Portal
# ---------------------------------------------------------------------------
def get_current_admin(request: Request, db: Session = Depends(get_db)) -> Optional[Usuario]:
    email = request.cookies.get(COOKIE_ADMIN)
    if not email:
        return None
    return db.query(Usuario).filter(Usuario.email == email, Usuario.ativo == True).first()  # noqa: E712


def get_current_empresa(request: Request, db: Session = Depends(get_db)) -> Optional[Usuario]:
    email = request.cookies.get(COOKIE_EMPRESA)
    if not email:
        # Super admin com cookie de admin válido também pode ser visto como empresa
        admin_email = request.cookies.get(COOKIE_ADMIN)
        if admin_email and request.cookies.get(COOKIE_IS_SUPER_ADMIN) == "1":
            return db.query(Usuario).filter(Usuario.email == admin_email, Usuario.ativo == True).first()  # noqa: E712
        return None
    return db.query(Usuario).filter(Usuario.email == email, Usuario.ativo == True).first()  # noqa: E712


def get_current_profissional(request: Request, db: Session = Depends(get_db)) -> Optional[Usuario]:
    email = request.cookies.get(COOKIE_PROFISSIONAL)
    if not email:
        # Super admin com cookie de admin válido também pode ser visto como profissional
        admin_email = request.cookies.get(COOKIE_ADMIN)
        if admin_email and request.cookies.get(COOKIE_IS_SUPER_ADMIN) == "1":
            return db.query(Usuario).filter(Usuario.email == admin_email, Usuario.ativo == True).first()  # noqa: E712
        return None
    return db.query(Usuario).filter(Usuario.email == email, Usuario.ativo == True).first()  # noqa: E712


def _is_html_request(request: Request) -> bool:
    accept = request.headers.get("accept", "") or ""
    return "text/html" in accept


def _fail_auth(request: Request, detail: str, redirect_url: str, status_code: int = status.HTTP_403_FORBIDDEN):
    """Levanta RedirectException para navegação HTML, HTTPException para API/fetch."""
    if _is_html_request(request):
        raise RedirectException(redirect_url)
    raise HTTPException(status_code=status_code, detail=detail)


def get_current_admin_required(request: Request, db: Session = Depends(get_db)) -> Usuario:
    admin = get_current_admin(request, db)
    roles_gestao = [RoleUsuario.super_admin, RoleUsuario.operacional, RoleUsuario.financeiro, RoleUsuario.comercial]
    if not admin or admin.role not in roles_gestao:
        _fail_auth(
            request,
            detail="Acesso negado: faça login no Portal de Gestão Interna.",
            redirect_url="/admin/login?erro=sem_permissao",
        )
    return admin


def get_current_empresa_required(request: Request, db: Session = Depends(get_db)) -> Usuario:
    emp = get_current_empresa(request, db)
    admin = get_current_admin(request, db)
    is_super = request.cookies.get(COOKIE_IS_SUPER_ADMIN) == "1"

    if not emp and not admin:
        _fail_auth(
            request,
            detail="Acesso negado: faça login no Portal Corporativo de Empresa.",
            redirect_url="/empresa/login?erro=sem_permissao",
        )

    # Empresa comum: apenas role empresa
    if emp and emp.role == RoleUsuario.empresa:
        return emp

    # Super admin: permite acesso ao portal empresa se tiver cookie de admin válido
    if admin and admin.role == RoleUsuario.super_admin and is_super:
        return admin

    _fail_auth(
        request,
        detail="Acesso negado: faça login no Portal Corporativo de Empresa.",
        redirect_url="/empresa/login?erro=sem_permissao",
    )


def get_current_profissional_required(request: Request, db: Session = Depends(get_db)) -> Usuario:
    prof = get_current_profissional(request, db)
    admin = get_current_admin(request, db)
    is_super = request.cookies.get(COOKIE_IS_SUPER_ADMIN) == "1"

    if not prof and not admin:
        _fail_auth(
            request,
            detail="Não autenticado",
            redirect_url="/profissional/login?erro=sem_permissao",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    # Profissional comum: apenas role profissional
    if prof and prof.role == RoleUsuario.profissional:
        return prof

    # Super admin: permite acesso ao portal profissional se tiver cookie de admin válido
    if admin and admin.role == RoleUsuario.super_admin and is_super:
        return admin

    _fail_auth(
        request,
        detail="Acesso negado: faça login no App do Profissional.",
        redirect_url="/profissional/login?erro=sem_permissao",
    )


def exigir_roles_html(roles_permitidos: List[RoleUsuario]):
    """
    Guard para rotas HTML que redireciona diretamente ao login adequado do portal.
    """
    def dependency(request: Request, db: Session = Depends(get_db)):
        path = request.url.path

        if path.startswith("/admin"):
            user = get_current_admin(request, db)
            redirect_target = "/admin/login?erro=sem_permissao"
        elif path.startswith("/empresa"):
            user = get_current_empresa(request, db)
            redirect_target = "/empresa/login?erro=sem_permissao"
        elif path.startswith("/profissional") or path.startswith("/profissionais"):
            user = get_current_profissional(request, db)
            redirect_target = "/profissional/login?erro=sem_permissao"
        else:
            user = get_current_admin(request, db) or get_current_empresa(request, db) or get_current_profissional(request, db)
            redirect_target = "/login?erro=sem_permissao"

        if not user or (user.role not in roles_permitidos and user.role != RoleUsuario.super_admin):
            raise RedirectException(redirect_target)

        return user

    return dependency


# ---------------------------------------------------------------------------
# Validação de status cadastral (pendente / aprovado)
# ---------------------------------------------------------------------------
def verificar_empresa_status_aprovacao(db: Session, usuario: Usuario) -> Empresa:
    """
    Retorna a Empresa se estiver aprovada.
    Levanta HTTPException 403 se o cadastro estiver pendente/bloqueado e o usuário
    não for super_admin.
    """
    is_super = usuario.role == RoleUsuario.super_admin

    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
    if not empresa:
        if is_super:
            empresa = db.query(Empresa).first()
        if not empresa:
            raise HTTPException(status_code=404, detail="Empresa não encontrada.")

    if not is_super and empresa.status_aprovacao != "aprovada":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cadastro pendente: aguarde a aprovação para publicar vagas de diária.",
        )

    return empresa


def verificar_profissional_status_aprovacao(db: Session, usuario: Usuario) -> Profissional:
    """
    Retorna o Profissional se estiver verificado.
    Levanta HTTPException 403 se o cadastro estiver pendente/suspenso e o usuário
    não for super_admin.
    """
    is_super = usuario.role == RoleUsuario.super_admin

    prof = db.query(Profissional).filter(Profissional.usuario_id == usuario.id).first()
    if not prof:
        if is_super:
            prof = db.query(Profissional).first()
        if not prof:
            raise HTTPException(status_code=404, detail="Profissional não encontrado.")

    if not is_super and prof.status_aprovacao != "verificado":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cadastro pendente: aguarde a aprovação para se candidatar ou aceitar vagas.",
        )

    return prof
