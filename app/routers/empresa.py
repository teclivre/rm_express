import logging
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Optional
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session, joinedload

from app.database import get_db
from app.models import Empresa, Vaga, Usuario, Checkin, RoleUsuario, ConfiguracaoSistema
from app.dependencies import get_current_empresa_required, registrar_auditoria
from app.services.precificacao import calcular_valor_diaria

router = APIRouter(prefix="/empresas", tags=["Empresas"])
templates = Jinja2Templates(directory="app/templates")
templates.env.cache = None

logger = logging.getLogger(__name__)

def get_config_valor(db: Session, chave: str, valor_padrao: str = "0") -> str:
    cfg = db.query(ConfiguracaoSistema).filter(ConfiguracaoSistema.chave == chave).first()
    return cfg.valor if cfg else valor_padrao


def get_taxa_cancelamento(db: Session, vaga: Vaga) -> float:
    tempo_criacao = vaga.criado_em
    tempo_atual = datetime.now(timezone.utc).replace(tzinfo=None)
    diferenca = tempo_atual - tempo_criacao
    if diferenca <= timedelta(minutes=60):
        return 0.0
    taxa_percentual = float(get_config_valor(db, "taxa_cancelamento_percentual", "15"))
    return round(vaga.valor_final * taxa_percentual / 100.0, 2)

@router.get("/empresa")
def dashboard_empresa(request: Request, usuario: Usuario = Depends(get_current_empresa_required)):
    return templates.TemplateResponse(request=request, name="empresa_dashboard.html", context={"request": request, "usuario": usuario})

@router.get("/modal-publicar")
def modal_publicar_vaga(request: Request, usuario: Usuario = Depends(get_current_empresa_required)):
    return templates.TemplateResponse(request=request, name="modal_publicar_vaga.html", context={"request": request, "usuario": usuario})

@router.post("/vagas/cotar")
def cotar_preco_diaria(request: Request, titulo: str = Form(...), data_vaga: str = Form(...), local: Optional[str] = Form("São José dos Campos - SP"), hora_entrada: Optional[str] = Form("08:00"), hora_saida: Optional[str] = Form("17:00"), db: Session = Depends(get_db), usuario: Usuario = Depends(get_current_empresa_required)):
    try:
        parsed_date = date.fromisoformat(data_vaga.strip())
    except Exception:
        parsed_date = date.today()
    resultado = calcular_valor_diaria(db=db, funcao=titulo, regiao_sjc=local or "São José dos Campos - SP", data_inicio=parsed_date, hora_entrada=hora_entrada or "08:00", hora_saida=hora_saida or "17:00", consultar_banco=False)
    return templates.TemplateResponse(request=request, name="partials/cotacao_resultado.html", context={"request": request, "resultado": resultado})

@router.post("/vagas")
def publicar_vaga(
    request: Request,
    titulo: str = Form(...),
    local: str = Form(...),
    numero: Optional[str] = Form(None),
    bairro: Optional[str] = Form(None),
    cep: Optional[str] = Form(None),
    latitude: Optional[str] = Form(None),
    longitude: Optional[str] = Form(None),
    data_vaga: Optional[str] = Form(None),
    datas_vagas: Optional[str] = Form(None),
    hora_entrada: Optional[str] = Form("08:00"),
    hora_saida: Optional[str] = Form("17:00"),
    descricao: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
):
    try:
        empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
        if not empresa:
            # Super admin pode testar com a primeira empresa disponível
            if usuario.role == RoleUsuario.super_admin:
                empresa = db.query(Empresa).first()
            if not empresa:
                return JSONResponse(
                    content={"detail": "Empresa não encontrada para este usuário."},
                    status_code=400,
                )

        # Determinar lista de datas (suporta publicação de múltiplas diárias)
        datas: list[date] = []
        if datas_vagas and datas_vagas.strip():
            for d in datas_vagas.split(","):
                d = d.strip()
                if not d:
                    continue
                try:
                    datas.append(date.fromisoformat(d))
                except Exception:
                    return JSONResponse(
                        content={"detail": f"Data inválida: {d}. Use o formato YYYY-MM-DD."},
                        status_code=400,
                    )
        else:
            if not data_vaga:
                return JSONResponse(
                    content={"detail": "Pelo menos uma data deve ser informada."},
                    status_code=400,
                )
            try:
                datas.append(date.fromisoformat(data_vaga.strip()))
            except Exception:
                return JSONResponse(
                    content={"detail": "Data da diária inválida. Use o formato YYYY-MM-DD."},
                    status_code=400,
                )

        if not datas:
            return JSONResponse(
                content={"detail": "Pelo menos uma data deve ser informada."},
                status_code=400,
            )

        # Validação: não permitir publicar vaga em data/horário que já passou
        agora = datetime.now(timezone.utc).replace(tzinfo=None)
        for parsed_date in datas:
            if parsed_date < agora.date():
                return JSONResponse(
                    content={"detail": f"Não é possível publicar vaga em data que já passou: {parsed_date.isoformat()}."},
                    status_code=400,
                )
            if parsed_date == agora.date():
                try:
                    hora_entrada_dt = datetime.strptime(hora_entrada or "08:00", "%H:%M").time()
                except Exception:
                    hora_entrada_dt = datetime.strptime("08:00", "%H:%M").time()
                if hora_entrada_dt < agora.time():
                    return JSONResponse(
                        content={"detail": f"Não é possível publicar vaga em horário que já passou: {parsed_date.isoformat()}."},
                        status_code=400,
                    )

        # Validação de latitude/longitude
        parsed_lat = None
        if latitude and latitude.strip():
            try:
                parsed_lat = float(latitude.strip())
            except ValueError:
                return JSONResponse(
                    content={"detail": "Latitude inválida."},
                    status_code=400,
                )
        parsed_lon = None
        if longitude and longitude.strip():
            try:
                parsed_lon = float(longitude.strip())
            except ValueError:
                return JSONResponse(
                    content={"detail": "Longitude inválida."},
                    status_code=400,
                )

        # Buscar taxa de cancelamento cadastrada no sistema de gestão
        taxa_cancelamento_percentual = float(get_config_valor(db, "taxa_cancelamento_percentual", "15"))

        # Gerar ID do lote para agrupar todas as diárias desta requisição como um único pacote
        lote_id = str(uuid.uuid4())

        vagas_criadas: list[Vaga] = []
        for parsed_date in datas:
            # Calcular precificação para cada data
            precificacao = calcular_valor_diaria(
                db=db, funcao=titulo, regiao_sjc=local, data_inicio=parsed_date,
                hora_entrada=hora_entrada or "08:00", hora_saida=hora_saida or "17:00",
                consultar_banco=False,
            )

            total_horas = precificacao["total_horas"]
            if total_horas <= 0 or total_horas > 24:
                return JSONResponse(
                    content={"detail": f"Total de horas inválido para {parsed_date.isoformat()}: {total_horas}h. Deve ser entre 0 e 24 horas."},
                    status_code=400,
                )

            # Calcular valor de cancelamento com base na taxa do sistema de gestão
            valor_cancelamento = round(precificacao["valor_final"] * taxa_cancelamento_percentual / 100.0, 2)

            db_vaga = Vaga(
                empresa_id=empresa.id, titulo=titulo, descricao=descricao,
                local=f"{local}, {numero or ''} - {bairro or ''}, {cep or ''}".strip(" ,-"),
                valor_diaria=precificacao["valor_final"], data_vaga=parsed_date,
                latitude=parsed_lat or -23.1896, longitude=parsed_lon or -45.8841,
                status="aberta", hora_entrada=precificacao["hora_entrada"],
                hora_saida=precificacao["hora_saida"], total_horas=total_horas,
                valor_hora_base=precificacao["valor_hora_base"], valor_base=precificacao["valor_base"],
                multiplicador_dinamico=precificacao["multiplicador_dinamico"],
                valor_final=precificacao["valor_final"],
                taxa_cancelamento=valor_cancelamento,
                lote_id=lote_id,
                preco_calculado_em=datetime.now(timezone.utc).replace(tzinfo=None),
            )
            db.add(db_vaga)
            vagas_criadas.append(db_vaga)

        db.commit()
        for v in vagas_criadas:
            db.refresh(v)

        # Auditoria
        try:
            registrar_auditoria(
                db, usuario.id, "PUBLICAR_VAGA", "Vaga",
                vagas_criadas[0].id if vagas_criadas else 0,
                f"{len(vagas_criadas)} diária(s) publicada(s): {titulo}",
            )
        except Exception:
            logger.exception("Erro ao registrar auditoria de publicação de vaga")

        vagas = db.query(Vaga).options(joinedload(Vaga.profissional)).filter(Vaga.empresa_id == empresa.id).order_by(Vaga.criado_em.desc()).all()
        total_valor = sum(v.valor_final for v in vagas) if vagas else 0.0
        return templates.TemplateResponse(
            request=request,
            name="partials/vaga_rows.html",
            context={
                "request": request,
                "vagas": vagas,
                "total_valor": total_valor,
                "status_filtro": "aberta",
                "agora": datetime.now(timezone.utc).replace(tzinfo=None),
            },
            headers={"HX-Trigger": "vagaPublicada"},
        )
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        logger.exception("Erro ao publicar vaga")
        return JSONResponse(content={"detail": str(e)}, status_code=400)

@router.get("/vagas/{vaga_id}/editar")
def modal_editar_vaga(vaga_id: int, request: Request, db: Session = Depends(get_db), usuario: Usuario = Depends(get_current_empresa_required)):
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
    if not empresa:
        if usuario.role == RoleUsuario.super_admin:
            empresa = db.query(Empresa).first()
        if not empresa:
            raise HTTPException(status_code=404, detail="Empresa não encontrada.")
    vaga = db.query(Vaga).filter(Vaga.id == vaga_id, Vaga.empresa_id == empresa.id).first()
    if not vaga: raise HTTPException(status_code=404, detail="Vaga não encontrada.")
    return templates.TemplateResponse(request=request, name="modal_editar_vaga.html", context={"request": request, "vaga": vaga})

@router.post("/vagas/{vaga_id}/editar")
def salvar_edicao_vaga(vaga_id: int, request: Request, titulo: str = Form(...), local: str = Form(...), numero: Optional[str] = Form(None), bairro: Optional[str] = Form(None), cep: Optional[str] = Form(None), latitude: Optional[str] = Form(None), longitude: Optional[str] = Form(None), data_vaga: str = Form(...), hora_entrada: Optional[str] = Form("08:00"), hora_saida: Optional[str] = Form("17:00"), descricao: Optional[str] = Form(None), db: Session = Depends(get_db), usuario: Usuario = Depends(get_current_empresa_required)):
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
    if not empresa:
        if usuario.role == RoleUsuario.super_admin:
            empresa = db.query(Empresa).first()
        if not empresa:
            raise HTTPException(status_code=404, detail="Empresa não encontrada.")
    vaga = db.query(Vaga).filter(Vaga.id == vaga_id, Vaga.empresa_id == empresa.id).first()
    if not vaga: raise HTTPException(status_code=404, detail="Vaga não encontrada.")
    
    parsed_date = date.fromisoformat(data_vaga.strip())
    precificacao = calcular_valor_diaria(db=db, funcao=titulo, regiao_sjc=local, data_inicio=parsed_date, hora_entrada=hora_entrada or "08:00", hora_saida=hora_saida or "17:00")
    
    vaga.titulo = titulo
    vaga.local = f"{local}, {numero or ''} - {bairro or ''}, {cep or ''}".strip(" ,-")
    if descricao:
        vaga.descricao = descricao
    vaga.data_vaga = parsed_date
    vaga.hora_entrada = precificacao["hora_entrada"]
    vaga.hora_saida = precificacao["hora_saida"]
    vaga.total_horas = precificacao["total_horas"]
    vaga.valor_hora_base = precificacao["valor_hora_base"]
    vaga.valor_base = precificacao["valor_base"]
    vaga.multiplicador_dinamico = precificacao["multiplicador_dinamico"]
    vaga.valor_final = precificacao["valor_final"]
    vaga.preco_calculado_em = datetime.now(timezone.utc).replace(tzinfo=None)
    db.commit()

    registrar_auditoria(db, usuario.id, "EDITAR_VAGA", "Vaga", vaga.id, "Vaga editada")
    vagas = db.query(Vaga).options(joinedload(Vaga.profissional)).filter(Vaga.empresa_id == empresa.id).order_by(Vaga.criado_em.desc()).all()
    return templates.TemplateResponse(request=request, name="partials/vaga_rows.html", context={"request": request, "vagas": vagas, "agora": datetime.now(timezone.utc).replace(tzinfo=None)}, headers={"HX-Trigger": "vagaPublicada"})

@router.post("/vagas/{vaga_id}/excluir")
def excluir_vaga(vaga_id: int, request: Request, db: Session = Depends(get_db), usuario: Usuario = Depends(get_current_empresa_required)):
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
    if not empresa:
        if usuario.role == RoleUsuario.super_admin:
            empresa = db.query(Empresa).first()
        if not empresa:
            raise HTTPException(status_code=404, detail="Empresa não encontrada.")
    vaga = db.query(Vaga).filter(Vaga.id == vaga_id, Vaga.empresa_id == empresa.id).first()
    if not vaga or vaga.status != "aberta": raise HTTPException(status_code=400, detail="Vaga não pode ser excluída.")
    
    taxa = get_taxa_cancelamento(db, vaga)
    vaga.status = "cancelada"; vaga.taxa_cancelamento = taxa
    db.commit()
    registrar_auditoria(db, usuario.id, "CANCELAR_VAGA", "Vaga", vaga.id, f"Vaga cancelada. Taxa: R$ {taxa}")

    vagas = db.query(Vaga).options(joinedload(Vaga.profissional)).filter(Vaga.empresa_id == empresa.id).order_by(Vaga.criado_em.desc()).all()
    return templates.TemplateResponse(request=request, name="partials/vaga_rows.html", context={"request": request, "vagas": vagas, "agora": datetime.now(timezone.utc).replace(tzinfo=None)}, headers={"HX-Trigger": "vagaPublicada"})

@router.post("/vagas/{vaga_id}/cancelar")
def cancelar_vaga_aceita(vaga_id: int, request: Request, db: Session = Depends(get_db), usuario: Usuario = Depends(get_current_empresa_required)):
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
    if not empresa:
        if usuario.role == RoleUsuario.super_admin:
            empresa = db.query(Empresa).first()
        if not empresa:
            raise HTTPException(status_code=404, detail="Empresa não encontrada.")

    try:
        vaga = db.query(Vaga).filter(Vaga.id == vaga_id, Vaga.empresa_id == empresa.id).with_for_update().first()
        if not vaga:
            raise HTTPException(status_code=404, detail="Vaga não encontrada.")
        if vaga.status != "aceita":
            raise HTTPException(status_code=400, detail="Apenas vagas aceitas podem ser canceladas.")

        checkin_existente = db.query(Checkin).filter(Checkin.vaga_id == vaga.id).first()
        if checkin_existente:
            raise HTTPException(status_code=400, detail="Não é possível cancelar: já há check-in registrado nesta vaga.")

        referencia = vaga.aceito_em or vaga.criado_em
        referencia = referencia.replace(tzinfo=None) if getattr(referencia, "tzinfo", None) is not None else referencia
        diferenca = datetime.now(timezone.utc).replace(tzinfo=None) - referencia

        taxa = 0.0
        if diferenca > timedelta(minutes=60):
            taxa = round(vaga.valor_final * 0.15, 2)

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
        logger.exception("Erro ao cancelar vaga pela empresa")
        raise HTTPException(status_code=400, detail=f"Erro ao cancelar: {str(e)}")

    registrar_auditoria(
        db, usuario.id, "CANCELAR_VAGA_EMPRESA", "Vaga", vaga.id,
        f"Vaga #{vaga.id} cancelada pela empresa. Taxa: R$ {taxa}",
    )

    vagas = db.query(Vaga).options(joinedload(Vaga.profissional)).filter(Vaga.empresa_id == empresa.id).order_by(Vaga.criado_em.desc()).all()
    return templates.TemplateResponse(
        request=request,
        name="partials/vaga_rows.html",
        context={"request": request, "vagas": vagas, "agora": datetime.now(timezone.utc).replace(tzinfo=None)},
        headers={"HX-Trigger": "vagaPublicada, vagaAceita"},
    )


@router.get("/perfil")
def perfil_empresa(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
):
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
    if not empresa:
        if usuario.role == RoleUsuario.super_admin:
            empresa = db.query(Empresa).first()
        if not empresa:
            raise HTTPException(status_code=404, detail="Empresa não encontrada.")
    return templates.TemplateResponse(
        request=request,
        name="empresa_perfil.html",
        context={"request": request, "empresa": empresa, "usuario": usuario},
    )


@router.get("/perfil/editar")
def editar_perfil_empresa(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
):
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
    if not empresa:
        if usuario.role == RoleUsuario.super_admin:
            empresa = db.query(Empresa).first()
        if not empresa:
            raise HTTPException(status_code=404, detail="Empresa não encontrada.")
    return templates.TemplateResponse(
        request=request,
        name="empresa_perfil_editar.html",
        context={"request": request, "empresa": empresa, "usuario": usuario},
    )


@router.post("/perfil/editar")
def salvar_edicao_perfil_empresa(
    request: Request,
    razao_social: str = Form(...),
    cnpj: str = Form(...),
    nome_fantasia: Optional[str] = Form(None),
    telefone: Optional[str] = Form(None),
    endereco: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
):
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
    if not empresa:
        if usuario.role == RoleUsuario.super_admin:
            empresa = db.query(Empresa).first()
        if not empresa:
            raise HTTPException(status_code=404, detail="Empresa não encontrada.")

    # Verificar se CNPJ já está em uso por outra empresa
    if cnpj != empresa.cnpj:
        existente = db.query(Empresa).filter(Empresa.cnpj == cnpj).first()
        if existente:
            return JSONResponse(
                content={"detail": "CNPJ já está cadastrado para outra empresa."},
                status_code=400,
            )

    empresa.razao_social = razao_social
    empresa.cnpj = cnpj
    empresa.nome_fantasia = nome_fantasia
    empresa.telefone = telefone
    empresa.endereco = endereco
    db.commit()

    registrar_auditoria(
        db, usuario.id, "EDITAR_PERFIL_EMPRESA", "Empresa", empresa.id, "Perfil da empresa editado"
    )

    return HTMLResponse(
        content="<div class='text-green-600 text-sm font-medium p-4'>Dados atualizados com sucesso!</div>",
        headers={"HX-Trigger": "perfilAtualizado"},
    )


@router.get("/vagas-tabela")
def listar_vagas_tabela(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
    status: Optional[str] = None,
):
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
    if not empresa and usuario.role == RoleUsuario.super_admin:
        empresa = db.query(Empresa).first()

    if not empresa:
        vagas = []
        total_valor = 0.0
        return templates.TemplateResponse(
            request=request,
            name="partials/vaga_rows.html",
            context={
                "request": request,
                "vagas": vagas,
                "total_valor": total_valor,
                "status_filtro": status or "aberta",
                "agora": datetime.now(timezone.utc).replace(tzinfo=None),
            },
        )

    query = db.query(Vaga).options(joinedload(Vaga.profissional)).filter(Vaga.empresa_id == empresa.id)

    # Default: mostrar apenas vagas abertas quando não houver filtro
    if status is None:
        query = query.filter(Vaga.status == "aberta")
    elif status != "todas":
        query = query.filter(Vaga.status == status)

    vagas = query.order_by(Vaga.criado_em.desc()).all()
    total_valor = sum(v.valor_final for v in vagas) if vagas else 0.0

    return templates.TemplateResponse(
        request=request,
        name="partials/vaga_rows.html",
        context={
            "request": request,
            "vagas": vagas,
            "total_valor": total_valor,
            "status_filtro": status or "aberta",
            "agora": datetime.now(timezone.utc).replace(tzinfo=None),
        },
    )


@router.get("/config/taxa-cancelamento")
def get_taxa_cancelamento_config(db: Session = Depends(get_db), usuario: Usuario = Depends(get_current_empresa_required)):
    """Retorna a taxa de cancelamento percentual cadastrada no sistema de gestão."""
    taxa_percentual = get_config_valor(db, "taxa_cancelamento_percentual", "15")
    return JSONResponse(content={"taxa_percentual": taxa_percentual})
