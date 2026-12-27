from typing import Optional, List, Generator, Union
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models import Usuario, RoleUsuario, AuditLog

# ---------------------------------------------------------------------------
# Nomes de Cookies isolados por Portal
# ---------------------------------------------------------------------------
COOKIE_ADMIN = "rm_admin_session"
COOKIE_EMPRESA = "rm_empresa_session"
COOKIE_PROFISSIONAL = "rm_prof_session"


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


def get_current_admin_required(request: Request, db: Session = Depends(get_db)) -> Usuario:
    admin = get_current_admin(request, db)
    roles_gestao = [RoleUsuario.super_admin, RoleUsuario.operacional, RoleUsuario.financeiro, RoleUsuario.comercial]
    if not admin or admin.role not in roles_gestao:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acesso negado: faça login no Portal de Gestão Interna."
        )
    return admin


def get_current_empresa(request: Request, db: Session = Depends(get_db)) -> Optional[Usuario]:
    email = request.cookies.get(COOKIE_EMPRESA)
    if not email:
        return None
    return db.query(Usuario).filter(Usuario.email == email, Usuario.ativo == True).first()  # noqa: E712


def get_current_empresa_required(request: Request, db: Session = Depends(get_db)) -> Usuario:
    emp = get_current_empresa(request, db)
    if not emp or (emp.role != RoleUsuario.empresa and emp.role != RoleUsuario.super_admin):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acesso negado: faça login no Portal Corporativo de Empresa."
        )
    return emp


def get_current_profissional(request: Request, db: Session = Depends(get_db)) -> Optional[Usuario]:
    email = request.cookies.get(COOKIE_PROFISSIONAL)
    if not email:
        return None
    return db.query(Usuario).filter(Usuario.email == email, Usuario.ativo == True).first()  # noqa: E712


def get_current_profissional_required(request: Request, db: Session = Depends(get_db)) -> Usuario:
    prof = get_current_profissional(request, db)
    if not prof:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Não autenticado"
        )
    if prof.role != RoleUsuario.profissional and prof.role != RoleUsuario.super_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acesso negado: faça login no App do Profissional."
        )
    return prof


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
