import hashlib
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Optional
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Vaga, Profissional, Checkin, Usuario, RoleUsuario, Empresa
from app.services.regras_negocio import (
    verificar_trava_habitualidade,
    verificar_conflito_agenda,
    calcular_distancia_metros,
    RAIO_MAXIMO_METROS,
)
from app.services.notificacoes import notification_manager
from app.routers.empresa import get_taxa_cancelamento
from app.schemas import CheckinRequest, CheckinOut
from app.dependencies import (
    exigir_roles_html,
    get_current_profissional_required,
    registrar_auditoria,
    verificar_profissional_status_aprovacao,
)
from app.routers.auth import pwd_context
from app.database import SessionLocal

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/profissionais", tags=["Profissionais"])
templates = Jinja2Templates(directory="app/templates")


def _from_json_filter(val):
    """Filtro Jinja2 que faz parse de JSON com logging de erros para não mascarar dados corrompidos."""
    if val is None or val == "":
        return []
    try:
        return json.loads(val)
    except Exception as e:
        logger.warning(
            "JSON corrompido no filtro 'from_json': valor=%s erro=%s",
            val[:100] if val else val, str(e),
        )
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


templates.env.filters["from_json"] = _from_json_filter
templates.env.filters["formatar_cpf"] = formatar_cpf
templates.env.filters["formatar_cep"] = formatar_cep


def validar_integridade_pacotes(vagas: list) -> list[str]:
    """Valida a integridade dos campos JSON das vagas. Retorna lista de mensagens de erro."""
    erros = []
    for vaga in vagas:
        for campo in ("datas_vaga", "valor_por_diaria"):
            valor = getattr(vaga, campo, None)
            if not valor:
                continue
            try:
                json.loads(valor)
            except Exception as e:
                erros.append(
                    "Vaga #%s (%s): campo '%s' com JSON corrompido (%s)"
                    % (vaga.id, vaga.titulo, campo, str(e))
                )
    return erros


def _obter_profissional(db: Session, usuario: Usuario) -> Profissional | None:
    return db.query(Profissional).filter(Profissional.usuario_id == usuario.id).first()


def _enriquecer_vagas_pacote(vagas):
    """Adiciona o campo 'valores_diferentes' a cada vaga que seja um pacote."""
    import json
    for vaga in vagas:
        try:
            datas = json.loads(vaga.datas_vaga) if vaga.datas_vaga else []
            vp = json.loads(vaga.valor_por_diaria) if vaga.valor_por_diaria else {}
        except Exception:
            datas = []
            vp = {}
        if len(datas) > 1 and vp:
            valores = [vp.get(d, vaga.valor_diaria) for d in datas]
            vaga.valores_diferentes = len(set(valores)) > 1
        else:
            vaga.valores_diferentes = False
    return vagas


@router.get("/profissional")
def dashboard_profissional(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(exigir_roles_html([RoleUsuario.profissional])),
):
    """Serve o dashboard HTML exclusivo do profissional."""
    prof = db.query(Profissional).filter(Profissional.usuario_id == usuario.id).first()
    if not prof and usuario.role == RoleUsuario.super_admin:
        prof = db.query(Profissional).first()
    prof_pendente = prof is not None and prof.status_aprovacao != "verificado"
    return templates.TemplateResponse(
        request=request,
        name="profissional_dashboard.html",
        context={
            "request": request,
            "usuario": usuario,
            "profissional": prof,
            "prof_pendente": prof_pendente,
        },
    )


@router.get("/vagas-partial")
def listar_vagas_partial(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(exigir_roles_html([RoleUsuario.profissional])),
):
    """Retorna fragmento HTML com lista de vagas disponíveis (suporte a ETag para polling leve)."""
    # Verificar status do profissional para banner/botões
    prof = db.query(Profissional).filter(Profissional.usuario_id == usuario.id).first()
    if not prof and usuario.role == RoleUsuario.super_admin:
        prof = db.query(Profissional).first()
    prof_pendente = prof is not None and prof.status_aprovacao != "verificado"

    # Buscar vagas já aceitas/finalizadas do profissional para verificar conflito de agenda
    vagas_aceitas_prof = []
    if prof:
        vagas_aceitas_prof = (
            db.query(Vaga)
            .filter(
                Vaga.profissional_id == prof.id,
                Vaga.status.in_(["aceita", "finalizada"]),
            )
            .all()
        )

    vagas = db.query(Vaga).filter(Vaga.status == "aberta").order_by(Vaga.criado_em.desc()).all()

    # Filtrar vagas que estariam em conflito de agenda para este profissional
    if prof and vagas_aceitas_prof:
        vagas_filtradas = []
        for vaga in vagas:
            # Para pacotes, verificar cada data do pacote
            datas_pacote = []
            if vaga.datas_vaga:
                try:
                    import json as _json
                    datas_pacote = _json.loads(vaga.datas_vaga)
                except Exception:
                    datas_pacote = []
            if not datas_pacote and vaga.data_vaga:
                datas_pacote = [vaga.data_vaga.isoformat()]

            em_conflito = False
            for d_iso in datas_pacote:
                try:
                    d = date.fromisoformat(d_iso)
                except Exception:
                    continue
                # Verificar conflito com cada vaga já aceita do profissional
                for va in vagas_aceitas_prof:
                    if va.data_vaga == d:
                        # Mesma data - verificar sobreposição de horário
                        from app.services.regras_negocio import (
                            _hora_para_minutos,
                            _horarios_sobrepoem,
                        )
                        e1 = _hora_para_minutos(vaga.hora_entrada)
                        s1 = _hora_para_minutos(vaga.hora_saida)
                        e2 = _hora_para_minutos(va.hora_entrada)
                        s2 = _hora_para_minutos(va.hora_saida)
                        if _horarios_sobrepoem(e1, s1, e2, s2):
                            em_conflito = True
                            break
                if em_conflito:
                    break

            if not em_conflito:
                vagas_filtradas.append(vaga)
        vagas = vagas_filtradas

    vagas = _enriquecer_vagas_pacote(vagas)

    # Validar integridade dos JSONs
    erros_json = validar_integridade_pacotes(vagas)
    if erros_json:
        for erro in erros_json:
            logger.warning("ERRO DE INTEGRIDADE JSON: %s", erro)

    html = templates.TemplateResponse(
        request=request,
        name="partials/vaga_card.html",
        context={"request": request, "vagas": vagas, "usuario": usuario, "erros_json": erros_json, "prof_pendente": prof_pendente}
    ).body

    etag = hashlib.md5(html).hexdigest()
    if_none_match = request.headers.get("if-none-match")
    if if_none_match and if_none_match.strip('"') == etag:
        return Response(
            status_code=304,
            headers={
                "ETag": f'"{etag}"',
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            },
        )

    return Response(
        content=html,
        media_type="text/html",
        headers={
            "ETag": f'"{etag}"',
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
        },
    )


@router.get("/diarias-partial")
def listar_minhas_diarias_partial(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(exigir_roles_html([RoleUsuario.profissional])),
    filtro: str = "aceitas",
):
    """Retorna fragmento HTML com as diárias aceitas pelo profissional logado."""
    prof = _obter_profissional(db, usuario)
    if not prof:
        html = templates.TemplateResponse(
            request=request,
            name="partials/diarias_aceitas.html",
            context={"request": request, "diarias": [], "usuario": usuario, "filtro_atual": filtro}
        ).body
        return Response(
            content=html,
            media_type="text/html",
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                "ETag": f'"{hashlib.md5(html).hexdigest()}"',
            },
        )

    # Mapeia filtro para status no banco
    if filtro == "aceitas":
        status_filtro = ["aceita"]
    elif filtro == "concluidas":
        status_filtro = ["finalizada"]
    elif filtro == "canceladas":
        status_filtro = ["cancelada"]
    else:
        status_filtro = ["aceita", "finalizada", "cancelada"]

    diarias = (
        db.query(Vaga)
        .filter(Vaga.profissional_id == prof.id, Vaga.status.in_(status_filtro))
        .order_by(Vaga.aceito_em.desc())
        .all()
    )
    diarias = _enriquecer_vagas_pacote(diarias)

    # Validar integridade dos JSONs
    erros_json = validar_integridade_pacotes(diarias)
    if erros_json:
        for erro in erros_json:
            logger.warning("ERRO DE INTEGRIDADE JSON: %s", erro)

    html = templates.TemplateResponse(
        request=request,
        name="partials/diarias_aceitas.html",
        context={"request": request, "diarias": diarias, "usuario": usuario, "profissional": prof, "erros_json": erros_json, "filtro_atual": filtro}
    ).body

    return Response(
        content=html,
        media_type="text/html",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "ETag": f'"{hashlib.md5(html).hexdigest()}"',
        },
    )


@router.post("/vagas/{vaga_id}/aceitar")
def aceitar_vaga(
    vaga_id: int,
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(exigir_roles_html([RoleUsuario.profissional])),
):
    """Aceita uma vaga aberta. Se a vaga pertencer a um lote (múltiplas datas),
    aceita todas as vagas do lote como um único pacote."""
    # Verifica status cadastral do profissional (bloqueia se pendente, exceto super_admin)
    prof = verificar_profissional_status_aprovacao(db, usuario)

    try:
        vaga = db.query(Vaga).filter(Vaga.id == vaga_id).with_for_update().first()
        if not vaga: raise HTTPException(status_code=404, detail="Vaga não encontrada.")
        if vaga.status != "aberta": raise HTTPException(status_code=400, detail="Esta vaga já foi aceita.")

        # Se a vaga pertence a um lote, aceitar todas as vagas do lote como pacote
        vagas_para_aceitar = [vaga]
        if vaga.lote_id:
            vagas_lote = db.query(Vaga).filter(
                Vaga.lote_id == vaga.lote_id,
                Vaga.status == "aberta"
            ).with_for_update().all()
            vagas_para_aceitar = vagas_lote

        # Verificar trava de habitualidade para cada data do lote
        is_super = usuario.role == RoleUsuario.super_admin
        for v in vagas_para_aceitar:
            verificar_trava_habitualidade(db, prof.id, v.empresa_id, v.data_vaga, is_super_admin=is_super)

        # Verificar conflito de agenda (dia + horário sobreposto)
        for v in vagas_para_aceitar:
            verificar_conflito_agenda(
                db,
                prof.id,
                v.data_vaga,
                hora_entrada=v.hora_entrada,
                hora_saida=v.hora_saida,
                vaga_id_excluir=vaga.id,
            )

        agora = datetime.now(timezone.utc).replace(tzinfo=None)
        for v in vagas_para_aceitar:
            v.status = "aceita"
            v.profissional_id = prof.id
            v.aceito_em = agora
            v.taxa_cancelamento = 0.0

        db.commit()
    except HTTPException as http_ex:
        db.rollback()
        raise http_ex
    except ValueError as ve:
        # Trava de negócio (ex.: habitualidade, conflito de agenda) — retorna HTML vazio
        # para não quebrar o swap do HTMX, mas dispara vagaAceita para refrescar as listas.
        # A mensagem de erro fica no corpo para o htmx:responseError exibir no toast.
        db.rollback()
        return HTMLResponse(
            content=str(ve),
            status_code=400,
            headers={
                "HX-Trigger": "vagaAceita",
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            },
        )
    except Exception as e:
        db.rollback()
        logger.exception("Erro ao aceitar vaga")
        return HTMLResponse(
            content=f"Erro ao aceitar: {str(e)}",
            status_code=400,
            headers={
                "HX-Trigger": "vagaAceita",
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            },
        )

    registrar_auditoria(db, usuario.id, "ACEITAR_VAGA", "Vaga", vaga.id, f"Vaga #{vaga.id} aceita (lote: {vaga.lote_id or 'única'})")

    # Verificar status para o partial de cards (botões desabilitados se pendente)
    prof_check = db.query(Profissional).filter(Profissional.usuario_id == usuario.id).first()
    if not prof_check and usuario.role == RoleUsuario.super_admin:
        prof_check = db.query(Profissional).first()
    prof_pendente = prof_check is not None and prof_check.status_aprovacao != "verificado"

    return templates.TemplateResponse(
        request=request,
        name="partials/vaga_card.html",
        context={
            "request": request,
            "vagas": db.query(Vaga).filter(Vaga.status == "aberta").all(),
            "usuario": usuario,
            "prof_pendente": prof_pendente,
        },
        headers={"HX-Trigger": "vagaAceita"},
    )


@router.post("/vagas/{vaga_id}/cancelar")
def cancelar_diaria(
    vaga_id: int,
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(exigir_roles_html([RoleUsuario.profissional])),
):
    # Verifica status cadastral do profissional (bloqueia se pendente, exceto super_admin)
    prof = verificar_profissional_status_aprovacao(db, usuario)

    try:
        vaga = db.query(Vaga).filter(Vaga.id == vaga_id, Vaga.profissional_id == prof.id).with_for_update().first()
        if not vaga:
            raise HTTPException(status_code=404, detail="Vaga não encontrada.")
        if vaga.status != "aceita":
            raise HTTPException(status_code=400, detail="Apenas vagas aceitas podem ser canceladas.")

        # Bloquear se já houver check-in ou conclusão
        checkin_existente = db.query(Checkin).filter(Checkin.vaga_id == vaga.id).first()
        if checkin_existente:
            raise HTTPException(status_code=409, detail="Não é possível cancelar: já há check-in registrado nesta vaga.")

        agora_utc = datetime.now(timezone.utc).replace(tzinfo=None)
        aceito_em = vaga.aceito_em
        if aceito_em and getattr(aceito_em, "tzinfo", None) is not None:
            aceito_em = aceito_em.astimezone(timezone.utc).replace(tzinfo=None)

        diferenca = agora_utc - (aceito_em or agora_utc)
        taxa = get_taxa_cancelamento(db, vaga)

        vaga.taxa_cancelamento = taxa
        vaga.status = "aberta"
        vaga.profissional_id = None
        vaga.aceito_em = None
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        logger.exception("Erro ao cancelar vaga")
        raise HTTPException(status_code=400, detail=f"Erro ao cancelar: {str(e)}")

    registrar_auditoria(
        db,
        usuario.id,
        "CANCELAR_VAGA",
        "Vaga",
        vaga.id,
        f"Cancelada pelo profissional. Taxa: R$ {taxa}",
    )

    diarias = (
        db.query(Vaga)
        .filter(Vaga.profissional_id == prof.id, Vaga.status.in_(["aceita", "finalizada"]))
        .order_by(Vaga.aceito_em.desc())
        .all()
    )
    return templates.TemplateResponse(
        request=request,
        name="partials/diarias_aceitas.html",
        context={"request": request, "diarias": diarias, "usuario": usuario, "profissional": prof},
        headers={"HX-Trigger": "vagaCancelada"},
    )

@router.post("/checkin")
def registrar_checkin(
    request: Request,
    vaga_id: int = Form(...),
    latitude: float = Form(...),
    longitude: float = Form(...),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(exigir_roles_html([RoleUsuario.profissional])),
):
    # Verifica status cadastral do profissional (bloqueia se pendente, exceto super_admin)
    prof = verificar_profissional_status_aprovacao(db, usuario)

    vaga = db.query(Vaga).filter(Vaga.id == vaga_id).first()
    if not vaga: raise HTTPException(status_code=404, detail="Vaga não encontrada.")
    
    checkin = Checkin(
        vaga_id=vaga_id,
        profissional_id=prof.id,
        latitude_entrada=latitude,
        longitude_entrada=longitude,
        timestamp_entrada=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    db.add(checkin)
    db.commit()
    registrar_auditoria(db, usuario.id, "CHECKIN_VAGA", "Vaga", vaga.id, f"Check-in na vaga #{vaga.id}")
    
    diarias = db.query(Vaga).filter(Vaga.profissional_id == prof.id, Vaga.status.in_(["aceita", "finalizada"])).all()
    return templates.TemplateResponse(
        request=request,
        name="partials/diarias_aceitas.html",
        context={"request": request, "diarias": diarias, "usuario": usuario, "profissional": prof}
    )


# ---------------------------------------------------------------------------
# Perfil do Profissional
# ---------------------------------------------------------------------------
@router.get("/perfil")
def perfil_profissional(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_profissional_required),
):
    """Página de visualização do perfil do profissional."""
    prof = db.query(Profissional).filter(Profissional.usuario_id == usuario.id).first()
    if not prof:
        if usuario.role == RoleUsuario.super_admin:
            prof = db.query(Profissional).first()
        if not prof:
            raise HTTPException(status_code=404, detail="Profissional não encontrado.")
    return templates.TemplateResponse(
        request=request,
        name="profissional_perfil.html",
        context={"request": request, "profissional": prof, "usuario": usuario},
    )


@router.get("/perfil/editar")
def editar_perfil_profissional(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_profissional_required),
):
    """Modal de edição do perfil do profissional (injetado via HTMX)."""
    prof = db.query(Profissional).filter(Profissional.usuario_id == usuario.id).first()
    if not prof:
        if usuario.role == RoleUsuario.super_admin:
            prof = db.query(Profissional).first()
        if not prof:
            raise HTTPException(status_code=404, detail="Profissional não encontrado.")
    return templates.TemplateResponse(
        request=request,
        name="profissional_perfil_editar.html",
        context={"request": request, "profissional": prof, "usuario": usuario},
    )


@router.post("/perfil/editar")
def salvar_edicao_perfil_profissional(
    request: Request,
    nome_completo: str = Form(...),
    cpf: str = Form(...),
    telefone: Optional[str] = Form(None),
    email: str = Form(...),
    cep: Optional[str] = Form(None),
    logradouro: Optional[str] = Form(None),
    numero: Optional[str] = Form(None),
    complemento: Optional[str] = Form(None),
    bairro: Optional[str] = Form(None),
    cidade: Optional[str] = Form(None),
    uf: Optional[str] = Form(None),
    chave_pix: Optional[str] = Form(None),
    senha_atual: Optional[str] = Form(None),
    nova_senha: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_profissional_required),
):
    """Salva as alterações do perfil do profissional."""
    prof = db.query(Profissional).filter(Profissional.usuario_id == usuario.id).first()
    if not prof:
        if usuario.role == RoleUsuario.super_admin:
            prof = db.query(Profissional).first()
        if not prof:
            raise HTTPException(status_code=404, detail="Profissional não encontrado.")

    # Normaliza máscaras (remove pontos, traços, barras, espaços)
    cpf_clean = re.sub(r'\D', '', cpf) if cpf else cpf
    cep_clean = re.sub(r'\D', '', cep) if cep else cep
    telefone_clean = re.sub(r'\D', '', telefone) if telefone else telefone

    # Validar CPF duplicado (exceto o próprio)
    if cpf_clean and cpf_clean != re.sub(r'\D', '', prof.cpf or ''):
        existente = db.query(Profissional).filter(Profissional.cpf == cpf_clean).first()
        if existente:
            return JSONResponse(
                content={"detail": "CPF já está cadastrado para outro profissional."},
                status_code=400,
            )

    # Validar e-mail duplicado (exceto o próprio)
    email_clean = email.strip().lower()
    if email_clean != usuario.email.strip().lower():
        existente = db.query(Usuario).filter(Usuario.email == email_clean).first()
        if existente:
            return JSONResponse(
                content={"detail": "E-mail já está cadastrado para outro usuário."},
                status_code=400,
            )

    # Alteração de senha (exige senha atual)
    if nova_senha:
        if not senha_atual:
            return JSONResponse(
                content={"detail": "Informe a senha atual para alterar a senha."},
                status_code=400,
            )
        if not pwd_context.verify(senha_atual, usuario.senha_hash):
            return JSONResponse(
                content={"detail": "Senha atual incorreta."},
                status_code=400,
            )
        # Busca o usuario na sessão atual para evitar conflito de sessões (Depends cria sessões separadas)
        usuario_sessao = db.query(Usuario).filter(Usuario.id == usuario.id).first()
        if usuario_sessao:
            usuario_sessao.senha_hash = pwd_context.hash(nova_senha)
    else:
        usuario_sessao = None

    # Atualiza dados do profissional
    prof.nome_completo = nome_completo.strip()
    prof.cpf = cpf_clean if cpf_clean else prof.cpf
    prof.telefone = telefone_clean
    prof.chave_pix = chave_pix.strip() if chave_pix else None

    # Endereço estruturado
    endereco_partes = []
    if logradouro:
        endereco_partes.append(logradouro.strip())
    if numero:
        endereco_partes.append(f", {numero.strip()}")
    if complemento:
        endereco_partes.append(f" - {complemento.strip()}")
    if bairro:
        endereco_partes.append(f", {bairro.strip()}")
    if cidade:
        endereco_partes.append(f" - {cidade.strip()}")
    if uf:
        endereco_partes.append(f" - {uf.strip()}")
    if cep_clean:
        endereco_partes.append(f" - CEP: {cep_clean}")
    prof.endereco = "".join(endereco_partes) if endereco_partes else None
    prof.cep = cep_clean
    prof.logradouro = logradouro.strip() if logradouro else None
    prof.numero = numero.strip() if numero else None
    prof.complemento = complemento.strip() if complemento else None
    prof.bairro = bairro.strip() if bairro else None
    prof.cidade = cidade.strip() if cidade else None
    prof.uf = uf.strip() if uf else None

    # Atualiza e-mail do usuário (na sessão atual para evitar conflito de Depends)
    if usuario_sessao:
        usuario_sessao.email = email_clean
    else:
        usuario_sessao_email = db.query(Usuario).filter(Usuario.id == usuario.id).first()
        if usuario_sessao_email:
            usuario_sessao_email.email = email_clean

    db.commit()
    registrar_auditoria(
        db, usuario.id, "EDITAR_PERFIL_PROFISSIONAL", "Profissional", prof.id,
        "Perfil do profissional editado",
    )

    return HTMLResponse(
        content="<div class='text-green-600 text-sm font-medium p-4'>Dados atualizados com sucesso!</div>",
        headers={"HX-Trigger": "perfilAtualizado"},
    )


@router.get("/notificacoes/sse")
async def notificacoes_sse(
    request: Request,
    usuario: Usuario = Depends(exigir_roles_html([RoleUsuario.profissional])),
):
    """
    Endpoint SSE para notificações em tempo real.
    O frontend se conecta aqui para receber eventos de novas vagas publicadas
    por empresas, disparando popups instantâneos no dashboard do profissional.
    """
    client_id = f"prof_{usuario.id}"
    queue = await notification_manager.register(client_id)

    return notification_manager.sse_response(client_id, queue)
