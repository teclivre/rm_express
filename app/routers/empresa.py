import hashlib
import json
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Optional
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session, joinedload

from app.database import get_db
from app.models import Empresa, Vaga, Usuario, Checkin, RoleUsuario, ConfiguracaoSistema, Profissional
from app.dependencies import get_current_empresa_required, registrar_auditoria
from app.services.precificacao import calcular_valor_pacote

router = APIRouter(prefix="/empresas", tags=["Empresas"])
templates = Jinja2Templates(directory="app/templates")
templates.env.cache = None


logger = logging.getLogger(__name__)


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

def get_config_valor(db: Session, chave: str, valor_padrao: str = "0") -> str:
    cfg = db.query(ConfiguracaoSistema).filter(ConfiguracaoSistema.chave == chave).first()
    return cfg.valor if cfg else valor_padrao


def _taxa_por_data(valor_diaria: float, taxa_percentual: float) -> float:
    """Calcula a taxa de cancelamento para uma única diária."""
    return round(valor_diaria * taxa_percentual / 100.0, 2)


def get_taxa_cancelamento(db: Session, vaga: Vaga) -> float:
    """Calcula a taxa de cancelamento de uma vaga/pacote.

    Para pacotes com múltiplas datas, a taxa é calculada individualmente
    por data (usando valor_por_diaria) e depois somada, de forma que
    datas com valores diferentes (ex: feriado vs dia comum) gerem
    taxas proporcionais ao seu próprio valor.
    """
    tempo_criacao = vaga.criado_em
    tempo_atual = datetime.now(timezone.utc).replace(tzinfo=None)
    diferenca = tempo_atual - tempo_criacao
    if diferenca <= timedelta(minutes=60):
        return 0.0

    taxa_percentual = float(get_config_valor(db, "taxa_cancelamento_percentual", "15"))

    # Se for um pacote com múltiplas datas e valores individuais, calcula por data
    try:
        valor_por_diaria = json.loads(vaga.valor_por_diaria) if vaga.valor_por_diaria else {}
    except Exception:
        valor_por_diaria = {}

    datas_pacote = []
    try:
        datas_pacote = json.loads(vaga.datas_vaga) if vaga.datas_vaga else []
    except Exception:
        datas_pacote = []

    if len(datas_pacote) > 1 and valor_por_diaria:
        taxa_total = 0.0
        for d_iso in datas_pacote:
            valor_dia = valor_por_diaria.get(d_iso, vaga.valor_diaria or 0.0)
            taxa_total += _taxa_por_data(valor_dia, taxa_percentual)
        return round(taxa_total, 2)

    # Diária única: taxa sobre o valor final
    return round(vaga.valor_final * taxa_percentual / 100.0, 2)

@router.get("/empresa")
def dashboard_empresa(request: Request, usuario: Usuario = Depends(get_current_empresa_required)):
    return templates.TemplateResponse(request=request, name="empresa_dashboard.html", context={"request": request, "usuario": usuario})

@router.get("/modal-publicar")
def modal_publicar_vaga(request: Request, usuario: Usuario = Depends(get_current_empresa_required)):
    return templates.TemplateResponse(request=request, name="modal_publicar_vaga.html", context={"request": request, "usuario": usuario})

@router.post("/vagas/cotar")
def cotar_preco_diaria(
    request: Request,
    titulo: str = Form(...),
    data_vaga: Optional[str] = Form(None),
    datas_vagas: Optional[str] = Form(None),
    local: Optional[str] = Form("São José dos Campos - SP"),
    hora_entrada: Optional[str] = Form("08:00"),
    hora_saida: Optional[str] = Form("17:00"),
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
):
    # Monta lista de datas ISO (YYYY-MM-DD) a partir de datas_vagas (vírgula) ou data_vaga única
    datas_iso: list[str] = []
    if datas_vagas and datas_vagas.strip():
        for d in datas_vagas.split(","):
            d = d.strip()
            if d:
                datas_iso.append(d)
    elif data_vaga and data_vaga.strip():
        datas_iso.append(data_vaga.strip())

    if not datas_iso:
        return templates.TemplateResponse(
            request=request,
            name="partials/cotacao_resultado.html",
            context={"request": request, "erro": "Informe ao menos uma data para cotação."},
        )

    # Validação de datas passadas (aviso visual - não bloqueia a cotação)
    hoje = date.today()
    datas_passadas_br: list[str] = []
    datas_iso_validas: list[str] = []
    for d_iso in datas_iso:
        try:
            d = date.fromisoformat(d_iso)
        except Exception:
            continue
        if d < hoje:
            datas_passadas_br.append(d.strftime("%d/%m/%Y"))
        else:
            datas_iso_validas.append(d_iso)

    try:
        resultado = calcular_valor_pacote(
            db=db,
            funcao=titulo,
            datas_iso=datas_iso_validas if datas_iso_validas else datas_iso,
            regiao_sjc=local or "São José dos Campos - SP",
            hora_entrada=hora_entrada or "08:00",
            hora_saida=hora_saida or "17:00",
            consultar_banco=False,
        )
    except ValueError as ve:
        return templates.TemplateResponse(
            request=request,
            name="partials/cotacao_resultado.html",
            context={"request": request, "erro": str(ve)},
        )
    except Exception as e:
        logger.exception("Erro ao calcular cotação do pacote")
        return templates.TemplateResponse(
            request=request,
            name="partials/cotacao_resultado.html",
            context={"request": request, "erro": f"Erro ao calcular cotação: {str(e)}"},
        )

    return templates.TemplateResponse(
        request=request,
        name="partials/cotacao_resultado.html",
        context={
            "request": request,
            "resultado": resultado,
            "datas_passadas": datas_passadas_br,
        },
    )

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

        # Determinar lista de datas ISO (YYYY-MM-DD)
        datas_iso: list[str] = []
        if datas_vagas and datas_vagas.strip():
            for d in datas_vagas.split(","):
                d = d.strip()
                if d:
                    datas_iso.append(d)
        elif data_vaga and data_vaga.strip():
            datas_iso.append(data_vaga.strip())

        if not datas_iso:
            return JSONResponse(
                content={"detail": "Pelo menos uma data deve ser informada."},
                status_code=400,
            )

        # Converte para objetos date e valida formato
        datas_parse: list[date] = []
        for d_iso in datas_iso:
            try:
                datas_parse.append(date.fromisoformat(d_iso))
            except Exception:
                return JSONResponse(
                    content={"detail": f"Data inválida: {d_iso}. Use o formato YYYY-MM-DD."},
                    status_code=400,
                )

        # Validação: não permitir publicar vaga em data/horário que já passou
        agora = datetime.now(timezone.utc).replace(tzinfo=None)
        hoje = agora.date()
        hora_entrada_str = hora_entrada or "08:00"
        try:
            hora_entrada_dt = datetime.strptime(hora_entrada_str, "%H:%M").time()
        except Exception:
            hora_entrada_dt = datetime.strptime("08:00", "%H:%M").time()

        datas_passadas: list[str] = []
        for parsed_date in datas_parse:
            data_br = parsed_date.strftime("%d/%m/%Y")
            if parsed_date < hoje:
                datas_passadas.append(data_br)
            elif parsed_date == hoje and hora_entrada_dt < agora.time():
                datas_passadas.append(f"{data_br} (horário {hora_entrada_str} já passou)")

        if datas_passadas:
            return JSONResponse(
                content={"detail": f"Não é possível publicar vaga em data(s) que já passou(ram): {', '.join(datas_passadas)}."},
                status_code=400,
            )

        # Validação: hora de entrada deve ser anterior à hora de saída
        try:
            hora_saida_dt = datetime.strptime(hora_saida or "17:00", "%H:%M").time()
        except Exception:
            hora_saida_dt = datetime.strptime("17:00", "%H:%M").time()
        if hora_entrada_dt >= hora_saida_dt:
            return JSONResponse(
                content={"detail": f"O horário de entrada ({hora_entrada_str}) deve ser anterior ao horário de saída ({hora_saida or '17:00'})."},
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

        # Calcular precificação do pacote (valor por data e total somado)
        resultado_pacote = calcular_valor_pacote(
            db=db,
            funcao=titulo,
            datas_iso=datas_iso,
            regiao_sjc=local or "São José dos Campos - SP",
            hora_entrada=hora_entrada_str,
            hora_saida=hora_saida or "17:00",
            consultar_banco=False,
        )

        quantidade_diarias = resultado_pacote.quantidade_diarias
        valor_total_pacote = resultado_pacote.valor_total_pacote
        valor_medio = resultado_pacote.valor_por_diaria_media
        data_inicial = datas_parse[0]
        data_final = datas_parse[-1]

        # Monta JSON de valor por diária: { "YYYY-MM-DD": valor, ... }
        valor_por_diaria_json = {}
        for item in resultado_pacote.detalhamento_por_data:
            valor_por_diaria_json[item.data_iso] = item.valor_final

        # Salvar como 1 único registro de Vaga (pacote)
        db_vaga = Vaga(
            empresa_id=empresa.id,
            titulo=titulo,
            descricao=descricao,
            local=f"{local}, {numero or ''} - {bairro or ''}, {cep or ''}".strip(" ,-"),
            valor_diaria=valor_medio,  # valor médio por diária (compatibilidade)
            data_vaga=data_inicial,  # primeira data (compatibilidade)
            latitude=parsed_lat or -23.1896,
            longitude=parsed_lon or -45.8841,
            status="aberta",
            hora_entrada=hora_entrada_str,
            hora_saida=hora_saida or "17:00",
            total_horas=resultado_pacote.detalhamento_por_data[0].total_horas if resultado_pacote.detalhamento_por_data else 8.0,
            valor_hora_base=resultado_pacote.detalhamento_por_data[0].valor_hora_base if resultado_pacote.detalhamento_por_data else 18.75,
            valor_base=resultado_pacote.detalhamento_por_data[0].valor_base if resultado_pacote.detalhamento_por_data else 150.00,
            multiplicador_dinamico=resultado_pacote.detalhamento_por_data[0].multiplicador_dinamico if resultado_pacote.detalhamento_por_data else 1.0,
            valor_final=valor_total_pacote,  # soma total do pacote
            taxa_cancelamento=round(valor_total_pacote * 0.15, 2),  # taxa sobre o total do pacote
            # Campos de pacote único
            datas_vaga=json.dumps(datas_iso),
            valor_por_diaria=json.dumps(valor_por_diaria_json),
            quantidade_diarias=quantidade_diarias,
            data_inicial=data_inicial,
            data_final=data_final,
            preco_calculado_em=datetime.now(timezone.utc).replace(tzinfo=None),
        )
        db.add(db_vaga)
        db.commit()
        db.refresh(db_vaga)

        # Auditoria
        try:
            registrar_auditoria(
                db, usuario.id, "PUBLICAR_VAGA", "Vaga",
                db_vaga.id,
                f"Pacote de {quantidade_diarias} diária(s) publicada(s): {titulo}",
            )
        except Exception:
            logger.exception("Erro ao registrar auditoria de publicação de pacote")

        # Retornar a tabela atualizada (mesmo fragmento de antes)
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
        logger.exception("Erro ao publicar pacote de vagas")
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

    # Preparar datas do pacote para pré-preenchimento do modal (formato ISO para inputs)
    datas_pacote = []
    try:
        import json as _json
        datas_pacote = _json.loads(vaga.datas_vaga) if vaga.datas_vaga else []
    except Exception:
        datas_pacote = []
    if not datas_pacote and vaga.data_vaga:
        datas_pacote = [vaga.data_vaga.isoformat()]

    return templates.TemplateResponse(
        request=request,
        name="modal_editar_vaga.html",
        context={"request": request, "vaga": vaga, "datas_pacote": datas_pacote}
    )


@router.get("/vagas/{vaga_id}/detalhes")
def detalhes_vaga(
    vaga_id: int,
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
):
    """Retorna os detalhes completos de uma vaga/pacote, incluindo cada data com seu valor individual."""
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
    if not empresa:
        if usuario.role == RoleUsuario.super_admin:
            empresa = db.query(Empresa).first()
        if not empresa:
            raise HTTPException(status_code=404, detail="Empresa não encontrada.")
    vaga = db.query(Vaga).filter(Vaga.id == vaga_id, Vaga.empresa_id == empresa.id).first()
    if not vaga:
        raise HTTPException(status_code=404, detail="Vaga não encontrada.")

    import json as _json

    # Datas do pacote
    datas_pacote: list[str] = []
    try:
        datas_pacote = _json.loads(vaga.datas_vaga) if vaga.datas_vaga else []
    except Exception:
        datas_pacote = []

    # Valor por data
    valor_por_diaria: dict[str, float] = {}
    try:
        valor_por_diaria = _json.loads(vaga.valor_por_diaria) if vaga.valor_por_diaria else {}
    except Exception:
        valor_por_diaria = {}

    # Montar detalhamento por data
    detalhamento = []
    for d_iso in datas_pacote:
        try:
            d_obj = date.fromisoformat(d_iso)
            d_br = d_obj.strftime("%d/%m/%Y")
        except Exception:
            d_br = d_iso
        detalhamento.append({
            "data_iso": d_iso,
            "data_br": d_br,
            "valor": valor_por_diaria.get(d_iso, vaga.valor_diaria),
        })

    # Profissional (se aceito)
    profissional = None
    if vaga.profissional_id:
        prof = db.query(Profissional).filter(Profissional.id == vaga.profissional_id).first()
        if prof:
            profissional = {
                "id": prof.id,
                "nome_completo": prof.nome_completo,
                "cpf": prof.cpf,
                "status_aprovacao": prof.status_aprovacao,
            }

    return JSONResponse(
        content={
            "id": vaga.id,
            "titulo": vaga.titulo,
            "local": vaga.local,
            "status": vaga.status,
            "quantidade_diarias": vaga.quantidade_diarias or len(datas_pacote) or 1,
            "valor_diaria_media": vaga.valor_diaria,
            "valor_final": vaga.valor_final,
            "data_inicial": vaga.data_inicial.isoformat() if vaga.data_inicial else None,
            "data_final": vaga.data_final.isoformat() if vaga.data_final else None,
            "hora_entrada": vaga.hora_entrada,
            "hora_saida": vaga.hora_saida,
            "criado_em": vaga.criado_em.isoformat() if vaga.criado_em else None,
            "aceito_em": vaga.aceito_em.isoformat() if vaga.aceito_em else None,
            "taxa_cancelamento": vaga.taxa_cancelamento or 0.0,
            "detalhamento_por_data": detalhamento,
            "profissional": profissional,
            "eh_pacote": len(datas_pacote) > 1,
        }
    )

@router.post("/vagas/{vaga_id}/editar")
def salvar_edicao_vaga(
    vaga_id: int,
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
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
    if not empresa:
        if usuario.role == RoleUsuario.super_admin:
            empresa = db.query(Empresa).first()
        if not empresa:
            raise HTTPException(status_code=404, detail="Empresa não encontrada.")
    vaga = db.query(Vaga).filter(Vaga.id == vaga_id, Vaga.empresa_id == empresa.id).first()
    if not vaga: raise HTTPException(status_code=404, detail="Vaga não encontrada.")

    # Determinar lista de datas ISO para edição (suporta pacote único)
    datas_iso: list[str] = []
    if datas_vagas and datas_vagas.strip():
        for d in datas_vagas.split(","):
            d = d.strip()
            if d:
                datas_iso.append(d)
    elif data_vaga and data_vaga.strip():
        datas_iso.append(data_vaga.strip())

    if not datas_iso:
        return JSONResponse(
            content={"detail": "Pelo menos uma data deve ser informada."},
            status_code=400,
        )

    datas_parse: list[date] = []
    for d_iso in datas_iso:
        try:
            datas_parse.append(date.fromisoformat(d_iso))
        except Exception:
            return JSONResponse(
                content={"detail": f"Data inválida: {d_iso}. Use o formato YYYY-MM-DD."},
                status_code=400,
            )

    # Validação de horário passado para cada data
    agora = datetime.now(timezone.utc).replace(tzinfo=None)
    hoje = agora.date()
    try:
        hora_entrada_dt = datetime.strptime(hora_entrada or "08:00", "%H:%M").time()
    except Exception:
        hora_entrada_dt = datetime.strptime("08:00", "%H:%M").time()

    for parsed_date in datas_parse:
        data_br = parsed_date.strftime("%d/%m/%Y")
        if parsed_date < hoje:
            return JSONResponse(
                content={"detail": f"Não é possível editar vaga para data que já passou: {data_br}."},
                status_code=400,
            )
        if parsed_date == hoje and hora_entrada_dt < agora.time():
            return JSONResponse(
                content={"detail": f"Não é possível editar vaga em horário que já passou: {data_br}."},
                status_code=400,
            )

    # Validação: hora de entrada deve ser anterior à hora de saída
    try:
        hora_saida_dt = datetime.strptime(hora_saida or "17:00", "%H:%M").time()
    except Exception:
        hora_saida_dt = datetime.strptime("17:00", "%H:%M").time()
    if hora_entrada_dt >= hora_saida_dt:
        return JSONResponse(
            content={"detail": f"O horário de entrada ({hora_entrada or '08:00'}) deve ser anterior ao horário de saída ({hora_saida or '17:00'})."},
            status_code=400,
        )

    # Recalcular precificação do pacote
    resultado_pacote = calcular_valor_pacote(
        db=db,
        funcao=titulo,
        datas_iso=datas_iso,
        regiao_sjc=local or "São José dos Campos - SP",
        hora_entrada=hora_entrada or "08:00",
        hora_saida=hora_saida or "17:00",
        consultar_banco=False,
    )

    quantidade_diarias = resultado_pacote.quantidade_diarias
    valor_total_pacote = resultado_pacote.valor_total_pacote
    valor_medio = resultado_pacote.valor_por_diaria_media
    data_inicial = datas_parse[0]
    data_final = datas_parse[-1]

    valor_por_diaria_json = {}
    for item in resultado_pacote.detalhamento_por_data:
        valor_por_diaria_json[item.data_iso] = item.valor_final

    vaga.titulo = titulo
    vaga.local = f"{local}, {numero or ''} - {bairro or ''}, {cep or ''}".strip(" ,-")
    if descricao:
        vaga.descricao = descricao
    vaga.data_vaga = data_inicial
    vaga.data_inicial = data_inicial
    vaga.data_final = data_final
    vaga.quantidade_diarias = quantidade_diarias
    vaga.datas_vaga = json.dumps(datas_iso)
    vaga.valor_por_diaria = json.dumps(valor_por_diaria_json)
    vaga.valor_diaria = valor_medio
    vaga.valor_final = valor_total_pacote
    vaga.hora_entrada = hora_entrada or "08:00"
    vaga.hora_saida = hora_saida or "17:00"
    vaga.total_horas = resultado_pacote.detalhamento_por_data[0].total_horas if resultado_pacote.detalhamento_por_data else 8.0
    vaga.valor_hora_base = resultado_pacote.detalhamento_por_data[0].valor_hora_base if resultado_pacote.detalhamento_por_data else 18.75
    vaga.valor_base = resultado_pacote.detalhamento_por_data[0].valor_base if resultado_pacote.detalhamento_por_data else 150.00
    vaga.multiplicador_dinamico = resultado_pacote.detalhamento_por_data[0].multiplicador_dinamico if resultado_pacote.detalhamento_por_data else 1.0
    vaga.preco_calculado_em = datetime.now(timezone.utc).replace(tzinfo=None)
    db.commit()

    registrar_auditoria(db, usuario.id, "EDITAR_VAGA", "Vaga", vaga.id, "Vaga/pacote editada")
    vagas = db.query(Vaga).options(joinedload(Vaga.profissional)).filter(Vaga.empresa_id == empresa.id).order_by(Vaga.criado_em.desc()).all()
    total_valor = sum(v.valor_final for v in vagas) if vagas else 0.0
    return templates.TemplateResponse(request=request, name="partials/vaga_rows.html", context={"request": request, "vagas": vagas, "total_valor": total_valor, "status_filtro": "aberta", "agora": datetime.now(timezone.utc).replace(tzinfo=None)}, headers={"HX-Trigger": "vagaPublicada"})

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
    total_valor = sum(v.valor_final for v in vagas) if vagas else 0.0
    return templates.TemplateResponse(request=request, name="partials/vaga_rows.html", context={"request": request, "vagas": vagas, "total_valor": total_valor, "status_filtro": "aberta", "agora": datetime.now(timezone.utc).replace(tzinfo=None)}, headers={"HX-Trigger": "vagaPublicada"})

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

        taxa = get_taxa_cancelamento(db, vaga)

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
    total_valor = sum(v.valor_final for v in vagas) if vagas else 0.0
    return templates.TemplateResponse(
        request=request,
        name="partials/vaga_rows.html",
        context={"request": request, "vagas": vagas, "total_valor": total_valor, "status_filtro": "aberta", "agora": datetime.now(timezone.utc).replace(tzinfo=None)},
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


def validar_integridade_pacotes(vagas: list[Vaga]) -> list[str]:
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
                "erros_json": [],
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

    # Validar integridade dos JSONs (detectar dados corrompidos sem mascarar)
    erros_json = validar_integridade_pacotes(vagas)
    if erros_json:
        for erro in erros_json:
            logger.warning("ERRO DE INTEGRIDADE JSON: %s", erro)

    return templates.TemplateResponse(
        request=request,
        name="partials/vaga_rows.html",
        context={
            "request": request,
            "vagas": vagas,
            "total_valor": total_valor,
            "status_filtro": status or "aberta",
            "agora": datetime.now(timezone.utc).replace(tzinfo=None),
            "erros_json": erros_json,
        },
    )


@router.get("/config/taxa-cancelamento")
def get_taxa_cancelamento_config(db: Session = Depends(get_db), usuario: Usuario = Depends(get_current_empresa_required)):
    """Retorna a taxa de cancelamento percentual cadastrada no sistema de gestão."""
    taxa_percentual = get_config_valor(db, "taxa_cancelamento_percentual", "15")
    return JSONResponse(content={"taxa_percentual": taxa_percentual})


# ---------------------------------------------------------------------------
# Endpoints de Live Sync (polling seguro)
# ---------------------------------------------------------------------------

@router.get("/api/sync-status")
def get_sync_status(usuario: Usuario = Depends(get_current_empresa_required)):
    """Retorna status de sincronia e timestamp para o indicador de relógio (1s)."""
    agora = datetime.now(timezone.utc).replace(tzinfo=None)
    return JSONResponse(
        content={
            "status": "online",
            "timestamp": agora.isoformat(),
            "hora_br": agora.strftime("%H:%M:%S"),
            "data_br": agora.strftime("%d/%m/%Y"),
        }
    )


@router.get("/api/carencia")
def get_carencia(db: Session = Depends(get_db), usuario: Usuario = Depends(get_current_empresa_required)):
    """Retorna HTML com contador de carência de 30 min (1s)."""
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
    if not empresa and usuario.role == RoleUsuario.super_admin:
        empresa = db.query(Empresa).first()

    agora = datetime.now(timezone.utc).replace(tzinfo=None)

    # Conta vagas criadas nos últimos 30 minutos (carência)
    limite = agora - timedelta(minutes=30)
    if empresa:
        qtd = (
            db.query(Vaga)
            .filter(Vaga.empresa_id == empresa.id, Vaga.criado_em >= limite)
            .count()
        )
    else:
        qtd = 0

    html = f"""
    <span class="text-xs font-medium text-amber-900 bg-amber-50 px-2 py-1 rounded border border-amber-200">
      Carência 30min: <strong>{qtd}</strong> nova(s)
    </span>
    """
    return HTMLResponse(content=html.strip())


@router.get("/vagas-partial")
def listar_vagas_partial(
    request: Request,
    db: Session = Depends(get_db),
    usuario: Usuario = Depends(get_current_empresa_required),
    status: Optional[str] = None,
):
    """Retorna fragmento HTML da tabela de vagas com suporte a ETag (polling leve, 5s)."""
    empresa = db.query(Empresa).filter(Empresa.usuario_id == usuario.id).first()
    if not empresa and usuario.role == RoleUsuario.super_admin:
        empresa = db.query(Empresa).first()

    if not empresa:
        vagas = []
        total_valor = 0.0
        html = templates.TemplateResponse(
            request=request,
            name="partials/vaga_rows.html",
            context={
                "request": request,
                "vagas": vagas,
                "total_valor": total_valor,
                "status_filtro": status or "aberta",
                "agora": datetime.now(timezone.utc).replace(tzinfo=None),
                "erros_json": [],
            },
        ).body
        etag = hashlib.md5(html).hexdigest()
        return Response(content=html, media_type="text/html", headers={"ETag": f'"{etag}"'})

    query = db.query(Vaga).options(joinedload(Vaga.profissional)).filter(Vaga.empresa_id == empresa.id)

    if status is None:
        query = query.filter(Vaga.status == "aberta")
    elif status != "todas":
        query = query.filter(Vaga.status == status)

    vagas = query.order_by(Vaga.criado_em.desc()).all()
    total_valor = sum(v.valor_final for v in vagas) if vagas else 0.0

    erros_json = validar_integridade_pacotes(vagas)
    if erros_json:
        for erro in erros_json:
            logger.warning("ERRO DE INTEGRIDADE JSON: %s", erro)

    html = templates.TemplateResponse(
        request=request,
        name="partials/vaga_rows.html",
        context={
            "request": request,
            "vagas": vagas,
            "total_valor": total_valor,
            "status_filtro": status or "aberta",
            "agora": datetime.now(timezone.utc).replace(tzinfo=None),
            "erros_json": erros_json,
        },
    ).body

    etag = hashlib.md5(html).hexdigest()
    # Suporte a If-None-Match para 304 Not Modified
    if_none_match = request.headers.get("if-none-match")
    if if_none_match and if_none_match.strip('"') == etag:
        return Response(status_code=304, headers={"ETag": f'"{etag}"'})

    return Response(content=html, media_type="text/html", headers={"ETag": f'"{etag}"'})
