import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Vaga, Profissional, Checkin, Usuario, RoleUsuario
from app.services.regras_negocio import (
    verificar_trava_habitualidade,
    calcular_distancia_metros,
    RAIO_MAXIMO_METROS,
)
from app.routers.empresa import get_taxa_cancelamento
from app.schemas import CheckinRequest, CheckinOut
from app.dependencies import exigir_roles_html, get_current_profissional_required, registrar_auditoria, verificar_profissional_status_aprovacao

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


templates.env.filters["from_json"] = _from_json_filter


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

    vagas = db.query(Vaga).filter(Vaga.status == "aberta").order_by(Vaga.criado_em.desc()).all()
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
        return Response(status_code=304, headers={"ETag": f'"{etag}"'})

    return Response(content=html, media_type="text/html", headers={"ETag": f'"{etag}"'})


@router.get("/diarias-partial")
def listar_minhas_diarias_partial(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(exigir_roles_html([RoleUsuario.profissional])),
):
    """Retorna fragmento HTML com as diárias aceitas pelo profissional logado (suporte a ETag)."""
    prof = _obter_profissional(db, usuario)
    if not prof:
        html = templates.TemplateResponse(
            request=request,
            name="partials/diarias_aceitas.html",
            context={"request": request, "diarias": [], "usuario": usuario}
        ).body
        etag = hashlib.md5(html).hexdigest()
        if_none_match = request.headers.get("if-none-match")
        if if_none_match and if_none_match.strip('"') == etag:
            return Response(status_code=304, headers={"ETag": f'"{etag}"'})
        return Response(content=html, media_type="text/html", headers={"ETag": f'"{etag}"'})

    diarias = db.query(Vaga).filter(Vaga.profissional_id == prof.id, Vaga.status.in_(["aceita", "finalizada"])).order_by(Vaga.aceito_em.desc()).all()
    diarias = _enriquecer_vagas_pacote(diarias)

    # Validar integridade dos JSONs
    erros_json = validar_integridade_pacotes(diarias)
    if erros_json:
        for erro in erros_json:
            logger.warning("ERRO DE INTEGRIDADE JSON: %s", erro)

    html = templates.TemplateResponse(
        request=request,
        name="partials/diarias_aceitas.html",
        context={"request": request, "diarias": diarias, "usuario": usuario, "erros_json": erros_json}
    ).body

    etag = hashlib.md5(html).hexdigest()
    if_none_match = request.headers.get("if-none-match")
    if if_none_match and if_none_match.strip('"') == etag:
        return Response(status_code=304, headers={"ETag": f'"{etag}"'})

    return Response(content=html, media_type="text/html", headers={"ETag": f'"{etag}"'})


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
        for v in vagas_para_aceitar:
            verificar_trava_habitualidade(db, prof.id, v.empresa_id, v.data_vaga)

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
    except Exception as e:
        db.rollback()
        logger.exception("Erro ao aceitar vaga")
        raise HTTPException(status_code=400, detail=f"Erro ao aceitar: {str(e)}")

    registrar_auditoria(db, usuario.id, "ACEITAR_VAGA", "Vaga", vaga.id, f"Vaga #{vaga.id} aceita (lote: {vaga.lote_id or 'única'})")

    return templates.TemplateResponse(
        request=request,
        name="partials/vaga_card.html",
        context={"request": request, "vagas": db.query(Vaga).filter(Vaga.status == "aberta").all(), "usuario": usuario},
        headers={"HX-Trigger": "vagaAceita"}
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
        context={"request": request, "diarias": diarias, "usuario": usuario},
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
        context={"request": request, "diarias": diarias, "usuario": usuario}
    )
