from datetime import datetime, timedelta, time, timezone
from typing import Optional
from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from passlib.context import CryptContext

from app.database import get_db
from app.models import Usuario, Empresa, Profissional, Vaga, AuditLog, RegraPrecificacao, RoleUsuario, Checkin
from app.dependencies import get_current_admin, exigir_roles_html, registrar_auditoria, COOKIE_ACTIVE_PORTAL

router = APIRouter(prefix="/admin", tags=["Painel Admin"])
templates = Jinja2Templates(directory="app/templates")
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# ---------------------------------------------------------------------------
# Configuração de cancelamento temporizado (gestão operacional)
# ---------------------------------------------------------------------------
MINUTOS_CARENCIA_ADMIN = 30
TAXA_CANCELAMENTO_ADMIN = 0.15
ANTECEDENCIA_MINIMA_HORAS = 2


@router.get("", response_model=None)
def admin_dashboard(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(exigir_roles_html([RoleUsuario.super_admin, RoleUsuario.operacional, RoleUsuario.financeiro, RoleUsuario.comercial])),
):
    """Painel principal do Admin."""
    total_empresas = db.query(Empresa).count()
    empresas_pendentes = db.query(Empresa).filter(Empresa.status_aprovacao == "pendente").count()
    total_profissionais = db.query(Profissional).count()
    profissionais_pendentes = db.query(Profissional).filter(Profissional.status_aprovacao == "pendente_docs").count()
    total_vagas = db.query(Vaga).count()
    vagas_abertas = db.query(Vaga).filter(Vaga.status == "aberta").count()
    
    audit_logs = db.query(AuditLog).order_by(AuditLog.criado_em.desc()).limit(15).all()

    return templates.TemplateResponse(
        request=request,
        name="admin_dashboard.html",
        context={
            "request": request,
            "usuario": usuario,
            "setor_ativo": "geral",
            "active_portal": request.cookies.get(COOKIE_ACTIVE_PORTAL, "admin"),
            "total_empresas": total_empresas,
            "empresas_pendentes": empresas_pendentes,
            "total_profissionais": total_profissionais,
            "profissionais_pendentes": profissionais_pendentes,
            "total_vagas": total_vagas,
            "vagas_abertas": vagas_abertas,
            "audit_logs": audit_logs,
        },
    )


@router.get("/operacional", response_model=None)
def admin_operacional(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(exigir_roles_html([RoleUsuario.operacional, RoleUsuario.super_admin])),
):
    """Setor Operacional: fila de profissionais e check-ins."""
    profissionais = db.query(Profissional).order_by(Profissional.criado_em.desc()).all()
    vagas_andamento = db.query(Vaga).filter(Vaga.status.in_(["aberta", "aceita"])).all()

    return templates.TemplateResponse(
        request=request,
        name="admin_dashboard.html",
        context={
            "request": request,
            "usuario": usuario,
            "setor_ativo": "operacional",
            "active_portal": request.cookies.get(COOKIE_ACTIVE_PORTAL, "admin"),
            "profissionais": profissionais,
            "vagas_andamento": vagas_andamento,
            "audit_logs": db.query(AuditLog).order_by(AuditLog.criado_em.desc()).limit(10).all(),
        },
    )


@router.post("/operacional/cancelar-vaga/{vaga_id}")
def admin_cancelar_vaga(
    vaga_id: int,
    request: Request,
    isento_taxa: Optional[str] = Form(None),
    justificativa: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(exigir_roles_html([RoleUsuario.operacional, RoleUsuario.super_admin])),
):
    """Cancela uma vaga aceita pela gestão operacional, com janela configurável e isenção de taxa."""

    try:
        ctx = db.begin_nested() if db.in_transaction() else db.begin()
        with ctx:
            vaga = db.query(Vaga).filter(Vaga.id == vaga_id).with_for_update().first()
            if not vaga:
                raise HTTPException(status_code=404, detail="Vaga não encontrada.")
            if vaga.status != "aceita":
                raise HTTPException(status_code=400, detail="Apenas vagas aceitas podem ser canceladas.")

            profissional_id = vaga.profissional_id
            empresa_id = vaga.empresa_id

            checkin_existente = db.query(Checkin).filter(Checkin.vaga_id == vaga.id).first()
            if checkin_existente:
                raise HTTPException(status_code=400, detail="Não é possível cancelar: já há check-in registrado nesta vaga.")

            # Janela de antecedência mínima do turno (não permite cancelar muito perto do início)
            if vaga.data_vaga and vaga.hora_entrada:
                try:
                    h, m = map(int, str(vaga.hora_entrada).split(":"))
                    inicio_turno = datetime.combine(vaga.data_vaga, time(h, m))
                    if datetime.now() - inicio_turno > -timedelta(hours=ANTECEDENCIA_MINIMA_HORAS):
                        raise HTTPException(
                            status_code=400,
                            detail=f"Não é possível cancelar com menos de {ANTECEDENCIA_MINIMA_HORAS}h de antecedência do turno.",
                        )
                except ValueError:
                    pass

            # Regra de carência configurável
            referencia = vaga.aceito_em or vaga.criado_em
            # Normaliza para datetime aware (UTC) para comparação consistente
            if referencia is not None:
                if getattr(referencia, "tzinfo", None) is None:
                    referencia = referencia.replace(tzinfo=timezone.utc)
                else:
                    referencia = referencia.astimezone(timezone.utc)
            diferenca = datetime.now(timezone.utc) - referencia

            isento = (isento_taxa == "on")
            taxa = 0.0
            if isento:
                if not justificativa or not justificativa.strip():
                    raise HTTPException(status_code=400, detail="Justificativa obrigatória para isenção de taxa.")
                detalhes_taxa = "Isento de taxa"
            elif diferenca > timedelta(minutes=MINUTOS_CARENCIA_ADMIN):
                taxa = round(vaga.valor_final * TAXA_CANCELAMENTO_ADMIN, 2)
                detalhes_taxa = f"Taxa aplicada: R$ {taxa}"
            else:
                detalhes_taxa = "Dentro da carência - sem taxa"

            vaga.status = "cancelada"
            vaga.taxa_cancelamento = taxa
            vaga.profissional_id = None
            vaga.aceito_em = None
            db.commit()
    except HTTPException as http_ex:
        db.rollback()
        raise http_ex
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"Erro ao cancelar: {str(e)}")

    detalhes = (
        f"Vaga #{vaga.id} cancelada pela gestão ({usuario.email}). {detalhes_taxa}."
        + (f" Justificativa de isenção: {justificativa.strip()}" if isento else "")
    )
    registrar_auditoria(
        db, usuario.id, "CANCELAR_VAGA_GESTAO", "Vaga", vaga.id, detalhes
    )

    # Listas atualizadas da empresa e do profissional
    vagas_empresa = (
        db.query(Vaga).filter(Vaga.empresa_id == empresa_id).order_by(Vaga.criado_em.desc()).all()
        if empresa_id else []
    )

    return templates.TemplateResponse(
        request=request,
        name="partials/vaga_rows_admin.html",
        context={"request": request, "vagas": vagas_empresa},
        headers={"HX-Trigger": "vagaPublicada, vagaAceita"},
    )


@router.post("/operacional/aprovar-profissional/{profissional_id}")
def aprovar_profissional(
    profissional_id: int,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(exigir_roles_html([RoleUsuario.operacional, RoleUsuario.super_admin])),
):
    """Aprova um profissional no sistema e registra auditoria."""
    prof = db.query(Profissional).filter(Profissional.id == profissional_id).first()
    if not prof:
        raise HTTPException(status_code=404, detail="Profissional não encontrado.")

    prof.status_aprovacao = "verificado"
    db.commit()

    registrar_auditoria(
        db=db,
        usuario_id=usuario.id,
        acao="APROVAR_PROFISSIONAL",
        entidade="Profissional",
        entidade_id=prof.id,
        detalhes=f"Profissional {prof.nome_completo} aprovado por {usuario.email}",
    )

    return RedirectResponse(url="/admin/operacional", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/comercial", response_model=None)
def admin_comercial(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(exigir_roles_html([RoleUsuario.comercial, RoleUsuario.super_admin])),
):
    """Setor Comercial: aprovação de empresas e disputas."""
    empresas = db.query(Empresa).order_by(Empresa.criado_em.desc()).all()

    return templates.TemplateResponse(
        request=request,
        name="admin_dashboard.html",
        context={
            "request": request,
            "usuario": usuario,
            "setor_ativo": "comercial",
            "active_portal": request.cookies.get(COOKIE_ACTIVE_PORTAL, "admin"),
            "empresas": empresas,
            "audit_logs": db.query(AuditLog).order_by(AuditLog.criado_em.desc()).limit(10).all(),
        },
    )


@router.post("/comercial/aprovar-empresa/{empresa_id}")
def aprovar_empresa(
    empresa_id: int,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(exigir_roles_html([RoleUsuario.comercial, RoleUsuario.super_admin])),
):
    """Aprova uma empresa no sistema e registra auditoria."""
    emp = db.query(Empresa).filter(Empresa.id == empresa_id).first()
    if not emp:
        raise HTTPException(status_code=404, detail="Empresa não encontrada.")

    emp.status_aprovacao = "aprovada"
    db.commit()

    registrar_auditoria(
        db=db,
        usuario_id=usuario.id,
        acao="APROVAR_EMPRESA",
        entidade="Empresa",
        entidade_id=emp.id,
        detalhes=f"Empresa {emp.razao_social} (CNPJ: {emp.cnpj}) aprovada por {usuario.email}",
    )

    return RedirectResponse(url="/admin/comercial", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/financeiro", response_model=None)
def admin_financeiro(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(exigir_roles_html([RoleUsuario.financeiro, RoleUsuario.super_admin])),
):
    """Setor Financeiro: repasses, comissões, conciliação e tarifas dinâmicas."""
    vagas_concluidas = db.query(Vaga).filter(Vaga.status == "finalizada").all()
    total_movimentado = sum(v.valor_final for v in vagas_concluidas)

    # Carregar regras de precificação dinâmica
    regras = db.query(RegraPrecificacao).all()
    if not regras:
        # Se vazio, cria regras padrão iniciais
        padroes = [
            ("Auxiliar de Limpeza", 150.00, 0.85, 1.80),
            ("Operador de Caixa", 165.00, 0.85, 1.80),
            ("Copeira", 160.00, 0.85, 1.80),
            ("Recepção", 180.00, 0.90, 1.90),
            ("Ajudante Geral", 145.00, 0.85, 1.75),
        ]
        for f, vb, mmin, mmax in padroes:
            r = RegraPrecificacao(funcao=f, valor_base_padrao=vb, multiplicador_min=mmin, multiplicador_max=mmax, ativo=True)
            db.add(r)
        db.commit()
        regras = db.query(RegraPrecificacao).all()

    return templates.TemplateResponse(
        request=request,
        name="admin_dashboard.html",
        context={
            "request": request,
            "usuario": usuario,
            "setor_ativo": "financeiro",
            "active_portal": request.cookies.get(COOKIE_ACTIVE_PORTAL, "admin"),
            "vagas_concluidas": vagas_concluidas,
            "total_movimentado": total_movimentado,
            "regras_precificacao": regras,
            "audit_logs": db.query(AuditLog).order_by(AuditLog.criado_em.desc()).limit(10).all(),
        },
    )


@router.post("/financeiro/regras/atualizar")
def atualizar_regra_precificacao(
    regra_id: int = Form(...),
    valor_base_padrao: float = Form(...),
    multiplicador_min: float = Form(...),
    multiplicador_max: float = Form(...),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(exigir_roles_html([RoleUsuario.financeiro, RoleUsuario.super_admin])),
):
    """Atualiza os parâmetros do motor de precificação dinâmica e registra auditoria."""
    regra = db.query(RegraPrecificacao).filter(RegraPrecificacao.id == regra_id).first()
    if not regra:
        raise HTTPException(status_code=404, detail="Regra de precificação não encontrada.")

    antigo_val = regra.valor_base_padrao
    regra.valor_base_padrao = valor_base_padrao
    regra.multiplicador_min = multiplicador_min
    regra.multiplicador_max = multiplicador_max
    db.commit()

    registrar_auditoria(
        db=db,
        usuario_id=usuario.id,
        acao="ATUALIZAR_REGRA_PRECIFICACAO",
        entidade="RegraPrecificacao",
        entidade_id=regra.id,
        detalhes=f"Função {regra.funcao}: valor base alterado de {antigo_val} para {valor_base_padrao} (Min: {multiplicador_min}, Max: {multiplicador_max}) por {usuario.email}",
    )

    return RedirectResponse(url="/admin/financeiro", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/equipe", response_model=None)
def admin_equipe(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(exigir_roles_html([RoleUsuario.super_admin])),
):
    """Gestão de Usuários Internos e Auditoria."""
    usuarios_internos = db.query(Usuario).filter(Usuario.role.in_([
        RoleUsuario.super_admin,
        RoleUsuario.operacional,
        RoleUsuario.financeiro,
        RoleUsuario.comercial
    ])).all()
    audit_logs = db.query(AuditLog).order_by(AuditLog.criado_em.desc()).limit(50).all()

    return templates.TemplateResponse(
        request=request,
        name="admin_dashboard.html",
        context={
            "request": request,
            "usuario": usuario,
            "setor_ativo": "equipe",
            "active_portal": request.cookies.get(COOKIE_ACTIVE_PORTAL, "admin"),
            "usuarios_internos": usuarios_internos,
            "audit_logs": audit_logs,
        },
    )


@router.post("/equipe/criar")
def criar_usuario_interno(
    request: Request,
    email: str = Form(...),
    senha: str = Form(...),
    role: RoleUsuario = Form(...),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(exigir_roles_html([RoleUsuario.super_admin])),
):
    """Cria um novo usuário interno."""
    existente = db.query(Usuario).filter(Usuario.email == email.strip()).first()
    if existente:
        return templates.TemplateResponse(
            request=request,
            name="partials/popup_erro_cadastro.html",
            context={
                "request": request,
                "erro_msg": f"Já existe um cadastro com o e-mail <strong>{email.strip()}</strong>.",
                "url_voltar": "/admin/equipe",
            },
        )

    novo_u = Usuario(
        email=email,
        senha_hash=pwd_context.hash(senha),
        role=role,
        ativo=True,
    )
    db.add(novo_u)
    db.commit()
    db.refresh(novo_u)

    registrar_auditoria(
        db=db,
        usuario_id=usuario.id,
        acao="CRIAR_USUARIO_INTERNO",
        entidade="Usuario",
        entidade_id=novo_u.id,
        detalhes=f"Criado usuário {email} com role {role.value} por {usuario.email}",
    )

    return RedirectResponse(url="/admin/equipe", status_code=status.HTTP_303_SEE_OTHER)
