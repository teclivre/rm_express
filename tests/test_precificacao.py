"""
Testes unitários do Motor de Precificação Dinâmica - RM Express

Cenários cobertos:
1. Vaga diurna comum (segunda-feira, 8h, sem adicionais)
2. Vaga noturna de domingo (turno 22h-06h, domingo)
3. Vaga urgente (< 6h de antecedência)
4. Baixa oferta de profissionais (alta razão oferta/demanda)
5. Pacote multi-dia em dd/mm/aaaa com desconto
6. Respeito ao piso mínimo (min_diaria)
7. Respeito ao teto de segurança (max_diaria)
8. Cotação acessível para empresa com cadastro pendente
9. Publicação bloqueada para empresa pendente (403)
10. E-mail master (super_admin) acessa todos os portais
"""

import sys
import os
import json
from datetime import date, datetime, timezone
from typing import Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.main import app
from app.database import SessionLocal, engine
from app.models import Base, Usuario, Empresa, RoleUsuario, RegraPrecificacao, PromocaoPrecificacao
from app.services.precificacao_dinamica import (
    calcular_precificacao,
    calcular_precificacao_pacote,
    PrecificacaoInput,
)
from app.schemas import PrecificacaoCotacaoOut

# ---------------------------------------------------------------------------
# Setup do banco de teste (SQLite em memória)
# ---------------------------------------------------------------------------

client = TestClient(app)

# Criar tabelas no banco de teste
Base.metadata.create_all(bind=engine)

import time
_counter = [0]

def _next_id() -> int:
    _counter[0] += 1
    # CNPJ único usando nanossegundos + contador (evita conflito entre execuções)
    return time.time_ns() % 100000000 + _counter[0]


def get_db() -> Session:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _criar_usuario_teste(db: Session, email: str, role: RoleUsuario, senha: str = "senha123") -> Usuario:
    """Cria um usuário de teste no banco."""
    from passlib.context import CryptContext
    pwd = CryptContext(schemes=["bcrypt"], deprecated="auto")
    usuario = Usuario(email=email, senha_hash=pwd.hash(senha), role=role, ativo=True)
    db.add(usuario)
    db.commit()
    db.refresh(usuario)
    return usuario


def _criar_empresa_teste(db: Session, usuario: Usuario, razao_social: str, cnpj: Optional[str] = None, status: str = "aprovada") -> Empresa:
    """Cria uma empresa de teste com CNPJ único."""
    if cnpj is None:
        nid = _next_id()
        cnpj = f"99.888.{nid%1000:03d}/0001-{nid%100:02d}"
    empresa = Empresa(
        usuario_id=usuario.id,
        razao_social=razao_social,
        cnpj=cnpj,
        nome_fantasia=razao_social,
        telefone="12",
        endereco="SJC",
        status_aprovacao=status,
    )
    db.add(empresa)
    db.commit()
    db.refresh(empresa)
    return empresa


def _criar_regra_precificacao(db: Session, funcao: str, valor_base: float = 150.00):
    """Cria uma regra de precificação para testes (remove regras existentes da mesma função)."""
    # Remove regras existentes para evitar duplicatas no índice
    db.query(RegraPrecificacao).filter(RegraPrecificacao.funcao == funcao).delete()
    db.commit()
    regra = RegraPrecificacao(
        funcao=funcao,
        regiao="São José dos Campos - SP",
        valor_base_padrao=valor_base,
        multiplicador_min=0.85,
        multiplicador_max=1.80,
        ativo=True,
    )
    db.add(regra)
    db.commit()
    db.refresh(regra)
    return regra


# ============================================================================
# TESTES DE UNIDADE - Motor de Precificação
# ============================================================================

def test_vaga_diurna_comum():
    """1. Vaga diurna comum: segunda-feira, 8h, sem adicionais."""
    db = SessionLocal()
    try:
        _criar_regra_precificacao(db, "Auxiliar de Limpeza", 150.00)

        entrada = PrecificacaoInput(
            funcao="Auxiliar de Limpeza",
            data_vaga=date(2026, 12, 28),  # Segunda-feira
            hora_entrada="09:00",
            hora_saida="17:00",  # 8h exatamente, fora de pico (07-09h e 17-19h)
            nivel_funcao="auxiliar",
            insalubridade="nao",
            periculosidade="nao",
            risco_cliente="baixo",
            taxa_historica_aceite=1.0,   # neutro: sem impacto
            margem_tributos_taxas=0.0,   # neutro: sem impacto
        )
        resultado = calcular_precificacao(db, entrada)

        # Segunda-feira: mult 1.00, sem feriado, sem noturno, sem pico
        # valor_base = 150 * (8/8) = 150
        # multiplicador_total = 1.00 (dia comum, sem adicionais)
        assert resultado.valor_calculado == 150.00, f"Esperado 150.00, got {resultado.valor_calculado}"
        assert resultado.quantidade_diarias == 1
        assert resultado.atingiu_piso is False
        assert resultado.atingiu_teto is False
        print(f"  ✓ Vaga diurna comum: R$ {resultado.valor_calculado:.2f}")
    finally:
        db.close()


def test_vaga_noturna_domingo():
    """2. Vaga noturna de domingo: turno 22h-06h, domingo."""
    db = SessionLocal()
    try:
        _criar_regra_precificacao(db, "Auxiliar de Limpeza", 150.00)

        entrada = PrecificacaoInput(
            funcao="Auxiliar de Limpeza",
            data_vaga=date(2026, 12, 27),  # Domingo
            hora_entrada="22:00",
            hora_saida="06:00",
            duracao_horas=8.0,
            nivel_funcao="auxiliar",
            insalubridade="nao",
            periculosidade="nao",
            risco_cliente="baixo",
        )
        resultado = calcular_precificacao(db, entrada)

        # Domingo: mult 1.50
        # Noturno: 8h noturnas de 8h = 100% → mult 1.30
        # valor_base = 150 * 1.0 = 150
        # multiplicador = 1.50 * 1.30 = 1.95
        # valor_bruto = 150 * 1.95 = 292.50
        # max_diaria = 150 * 1.80 = 270 → atingiu teto!
        assert resultado.atingiu_teto is True, f"Esperado atingiu_teto=True, got {resultado.atingiu_teto}"
        assert resultado.valor_calculado == 270.00, f"Esperado 270.00 (teto), got {resultado.valor_calculado:.2f}"
        assert resultado.requer_revisao_manual is True
        print(f"  ✓ Vaga noturna domingo: R$ {resultado.valor_calculado:.2f} (atingiu teto R$ 270.00)")
    finally:
        db.close()


def test_vaga_urgente_menos_6h():
    """3. Vaga urgente: menos de 6h de antecedência."""
    db = SessionLocal()
    try:
        _criar_regra_precificacao(db, "Recepcionista", 180.00)

        entrada = PrecificacaoInput(
            funcao="Recepcionista",
            data_vaga=date.today(),  # Hoje = mesmo dia
            hora_entrada="08:00",
            hora_saida="17:00",
            urgencia_antecedencia="mesmo_dia",
            nivel_funcao="operacional",
            insalubridade="nao",
            periculosidade="nao",
            risco_cliente="baixo",
        )
        resultado = calcular_precificacao(db, entrada)

        # Mesmo dia: adicional urgência R$ 50
        # valor_base = 180
        # valor_bruto = 180 * 1.0 = 180
        # adicionais = 50 (urgência)
        # valor = 180 + 50 = 230
        assert resultado.valor_calculado >= 230.00, f"Esperado >= 230.00, got {resultado.valor_calculado:.2f}"
        print(f"  ✓ Vaga urgente (<6h): R$ {resultado.valor_calculado:.2f} (inclui adicional urgência)")
    finally:
        db.close()


def test_baixa_oferta_profissionais():
    """4. Baixa oferta de profissionais: alta razão oferta/demanda."""
    db = SessionLocal()
    try:
        _criar_regra_precificacao(db, "Auxiliar de Limpeza", 150.00)

        entrada = PrecificacaoInput(
            funcao="Auxiliar de Limpeza",
            data_vaga=date(2026, 12, 28),
            hora_entrada="08:00",
            hora_saida="17:00",
            razao_oferta_demanda=5.0,  # 5 vagas por profissional = alta demanda
            nivel_funcao="auxiliar",
            insalubridade="nao",
            periculosidade="nao",
            risco_cliente="baixo",
        )
        resultado = calcular_precificacao(db, entrada)

        # razao=5.0: mult = 1.0 + (5-1)*0.35 = 2.4 → clamp 1.60
        # valor = 150 * 1.60 = 240 → acima do teto (150*1.80=270), então 240
        # Na verdade 240 < 270, então não atinge teto
        assert resultado.valor_calculado > 150.00, f"Esperado > 150.00, got {resultado.valor_calculado:.2f}"
        print(f"  ✓ Baixa oferta (razão 5.0): R$ {resultado.valor_calculado:.2f}")
    finally:
        db.close()


def test_pacote_multi_dia_desconto():
    """5. Pacote multi-dia em dd/mm/aaaa com desconto."""
    db = SessionLocal()
    try:
        _criar_regra_precificacao(db, "Copeira", 160.00)
        # Limpar promoções para Copeira para não afetar este teste isolado
        db.query(PromocaoPrecificacao).filter(PromocaoPrecificacao.funcao == "Copeira").delete()
        db.commit()

        entrada = PrecificacaoInput(
            funcao="Copeira",
            data_vaga=date(2026, 12, 28),
            hora_entrada="09:00",
            hora_saida="17:00",  # 8h exatamente, fora de pico
            desconto_pacote=0.10,  # 10% desconto para pacote
            nivel_funcao="auxiliar",  # mult 1.00 para isolar teste de desconto
            insalubridade="nao",
            periculosidade="nao",
            risco_cliente="baixo",
            taxa_historica_aceite=1.0,   # neutro
            margem_tributos_taxas=0.0,   # neutro
        )
        datas = ["2026-12-28", "2026-12-29", "2026-12-30"]  # Seg, Ter, Qua
        resultado = calcular_precificacao_pacote(db, entrada, datas)

        assert resultado.quantidade_diarias == 3
        assert len(resultado.valor_por_dia) == 3
        # Cada dia: 160 (seg-qua, sem adicionais, taxa aceito=1.0, margem=0.0, nível 1.00)
        # Com desconto 10%: 160 * 0.9 = 144 por dia
        # Total: 144 * 3 = 432
        assert abs(resultado.valor_total_pacote - 432.00) < 0.01, f"Esperado ~432.00, got {resultado.valor_total_pacote:.2f}"
        print(f"  ✓ Pacote 3 dias com 10% desconto: R$ {resultado.valor_total_pacote:.2f} total, {resultado.valor_calculado:.2f}/dia")
    finally:
        db.close()


def test_respeito_piso_minimo():
    """6. Respeito ao piso mínimo (min_diaria)."""
    db = SessionLocal()
    try:
        _criar_regra_precificacao(db, "Ajudante Geral", 145.00)

        entrada = PrecificacaoInput(
            funcao="Ajudante Geral",
            data_vaga=date(2026, 12, 28),
            hora_entrada="08:00",
            hora_saida="12:00",  # 4h = meia diária
            duracao_horas=4.0,
            nivel_funcao="auxiliar",
            insalubridade="nao",
            periculosidade="nao",
            risco_cliente="baixo",
            min_diaria=100.00,  # Piso forçado
            max_diaria=500.00,
        )
        resultado = calcular_precificacao(db, entrada)

        # valor_base = 145 * (4/8) = 72.50
        # Com min_diaria=100, deve ser limitado ao piso
        assert resultado.atingiu_piso is True, f"Esperado atingiu_piso=True, got {resultado.atingiu_piso}"
        assert resultado.valor_calculado == 100.00, f"Esperado 100.00 (piso), got {resultado.valor_calculado:.2f}"
        print(f"  ✓ Piso mínimo: R$ {resultado.valor_calculado:.2f} (base seria R$ 72.50)")
    finally:
        db.close()


def test_respeito_teto_seguranca():
    """7. Respeito ao teto de segurança (max_diaria)."""
    db = SessionLocal()
    try:
        _criar_regra_precificacao(db, "Técnico de Segurança", 280.00)

        entrada = PrecificacaoInput(
            funcao="Técnico de Segurança",
            data_vaga=date(2026, 12, 27),  # Domingo
            hora_entrada="22:00",
            hora_saida="06:00",
            duracao_horas=8.0,
            nivel_funcao="especialista",
            insalubridade="alta",
            periculosidade="sim",
            risco_cliente="alto",
            min_diaria=100.00,
            max_diaria=500.00,
        )
        resultado = calcular_precificacao(db, entrada)

        # Domingo: 1.50, Noturno: 1.30, Especialista: 1.85, Risco alto: 1.25
        # Insalubridade alta: 40%, Periculosidade: 30% = 70% sobre base
        # valor_base = 280
        # multiplicador = 1.5 * 1.3 * 1.85 * 1.25 ≈ 4.49
        # valor_bruto = 280 * 4.49 ≈ 1257 → muito acima do teto 500
        assert resultado.atingiu_teto is True, f"Esperado atingiu_teto=True, got {resultado.atingiu_teto}"
        assert resultado.valor_calculado == 500.00, f"Esperado 500.00 (teto), got {resultado.valor_calculado:.2f}"
        assert resultado.requer_revisao_manual is True
        print(f"  ✓ Teto segurança: R$ {resultado.valor_calculado:.2f} (requer revisão manual)")
    finally:
        db.close()


def test_breakdown_auditoria():
    """Verifica que o breakdown contém todos os fatores aplicados."""
    db = SessionLocal()
    try:
        _criar_regra_precificacao(db, "Auxiliar de Limpeza", 150.00)

        entrada = PrecificacaoInput(
            funcao="Auxiliar de Limpeza",
            data_vaga=date(2026, 12, 27),  # Domingo
            hora_entrada="22:00",
            hora_saida="06:00",
            urgencia_antecedencia="mesmo_dia",
            insalubridade="baixa",
            certificacoes_epis=["NR10", "CNH"],
            distancia_raio_km=15.0,
            acesso_transporte="dificil",
            risco_cliente="medio",
        )
        resultado = calcular_precificacao(db, entrada)

        variaveis = {f.variavel for f in resultado.breakdown}
        assert "dia_da_semana" in variaveis
        assert "turno_noturno" in variaveis
        assert "urgencia_antecedencia" in variaveis
        assert "insalubridade_periculosidade" in variaveis
        assert "certificacoes_epis" in variaveis
        assert "distancia_raio_km" in variaveis
        assert "acesso_transporte" in variaveis
        assert "risco_cliente" in variaveis
        assert resultado.total_adicionais > 0
        print(f"  ✓ Breakdown: {len(resultado.breakdown)} fatores, adicionais R$ {resultado.total_adicionais:.2f}")
    finally:
        db.close()


# ============================================================================
# TESTES DE INTEGRAÇÃO - Endpoints HTTP
# ============================================================================

def test_cotar_acessivel_empresa_pendente():
    """8. Cotação acessível para empresa com cadastro pendente."""
    db = SessionLocal()
    try:
        # Criar usuário empresa com cadastro pendente
        usuario = _criar_usuario_teste(db, f"pendente_{datetime.now().timestamp()}@test.com", RoleUsuario.empresa)
        _criar_empresa_teste(db, usuario, "Empresa Pendente", status="pendente")
        _criar_regra_precificacao(db, "Auxiliar de Limpeza", 150.00)

        from passlib.context import CryptContext
        pwd = CryptContext(schemes=["bcrypt"], deprecated="auto")

        # Login
        r = client.post("/empresa/login", data={"login_id": usuario.email, "senha": "senha123"}, follow_redirects=False)
        assert r.status_code == 303
        cookies = r.cookies

        # Cotação deve funcionar mesmo com cadastro pendente
        r = client.post(
            "/empresas/vagas/cotar",
            data={"titulo": "Auxiliar de Limpeza", "data_vaga": "2026-12-28", "hora_entrada": "08:00", "hora_saida": "17:00"},
            headers={"Accept": "application/json"},
            cookies=cookies,
        )
        assert r.status_code == 200, f"Esperado 200, got {r.status_code}: {r.text}"
        data = r.json()
        assert "valor_calculado" in data
        assert data["valor_calculado"] > 0
        print(f"  ✓ Cotação empresa pendente: R$ {data['valor_calculado']:.2f} (status 200)")
    finally:
        db.close()


def test_publicar_bloqueado_empresa_pendente():
    """9. Publicação bloqueada para empresa com cadastro pendente (403)."""
    db = SessionLocal()
    try:
        # Criar usuário empresa com cadastro pendente
        usuario = _criar_usuario_teste(db, f"pendente2_{datetime.now().timestamp()}@test.com", RoleUsuario.empresa)
        _criar_empresa_teste(db, usuario, "Empresa Pendente 2", status="pendente")

        from passlib.context import CryptContext
        pwd = CryptContext(schemes=["bcrypt"], deprecated="auto")

        # Login
        r = client.post("/empresa/login", data={"login_id": usuario.email, "senha": "senha123"}, follow_redirects=False)
        assert r.status_code == 303
        cookies = r.cookies

        # Publicação deve ser bloqueada com 403
        r = client.post(
            "/empresas/vagas",
            data={
                "titulo": "Auxiliar de Limpeza",
                "local": "São José dos Campos - SP",
                "data_vaga": "2026-12-28",
                "hora_entrada": "08:00",
                "hora_saida": "17:00",
            },
            cookies=cookies,
        )
        assert r.status_code == 403, f"Esperado 403, got {r.status_code}"
        print(f"  ✓ Publicação bloqueada empresa pendente: status 403")
    finally:
        db.close()


def test_master_super_admin_acesso_total():
    """10. E-mail master (super_admin) acessa todos os portais."""
    db = SessionLocal()
    try:
        # O super_admin já existe via seed_admin.py, mas vamos garantir
        usuario = db.query(Usuario).filter(Usuario.email == "admin@rmexpress.com.br").first()
        if not usuario:
            from passlib.context import CryptContext
            pwd = CryptContext(schemes=["bcrypt"], deprecated="auto")
            usuario = Usuario(
                email="admin@rmexpress.com.br",
                senha_hash=pwd.hash("Admin@RM2026"),
                role=RoleUsuario.super_admin,
                ativo=True,
            )
            db.add(usuario)
            db.commit()
            db.refresh(usuario)

        # Login como master
        r = client.post("/admin/login", data={"email": "admin@rmexpress.com.br", "senha": "Admin@RM2026"}, follow_redirects=False)
        assert r.status_code in (200, 303), f"Login falhou: {r.status_code}"
        cookies = r.cookies
        assert "rm_is_super_admin" in cookies
        assert cookies.get("rm_is_super_admin") == "1"

        # Acesso a /admin
        r = client.get("/admin", cookies=cookies, headers={"Accept": "text/html"})
        assert r.status_code == 200, f"/admin: {r.status_code}"

        # Acesso a /empresas/empresa
        r = client.get("/empresas/empresa", cookies=cookies, headers={"Accept": "text/html"})
        assert r.status_code == 200, f"/empresas/empresa: {r.status_code}"

        # Acesso a /profissional
        r = client.get("/profissional", cookies=cookies, headers={"Accept": "text/html"})
        assert r.status_code == 200, f"/profissional: {r.status_code}"

        print("  ✓ Master super_admin: acesso total a /admin, /empresas/empresa, /profissional")
    finally:
        db.close()


def test_cotar_json_response():
    """Verifica que a cotação retorna JSON quando solicitado."""
    db = SessionLocal()
    try:
        usuario = _criar_usuario_teste(db, f"json_{datetime.now().timestamp()}@test.com", RoleUsuario.empresa)
        _criar_empresa_teste(db, usuario, "Empresa JSON")
        _criar_regra_precificacao(db, "Recepcionista", 180.00)

        from passlib.context import CryptContext
        pwd = CryptContext(schemes=["bcrypt"], deprecated="auto")

        r = client.post("/empresa/login", data={"login_id": usuario.email, "senha": "senha123"}, follow_redirects=False)
        cookies = r.cookies

        r = client.post(
            "/empresas/vagas/cotar",
            data={
                "titulo": "Recepcionista",
                "data_vaga": "2026-12-28",
                "hora_entrada": "08:00",
                "hora_saida": "17:00",
            },
            headers={"Accept": "application/json"},
            cookies=cookies,
        )
        assert r.status_code == 200
        data = r.json()
        assert "valor_calculado" in data
        assert "valor_por_dia" in data
        assert "breakdown" in data
        assert "valor_total_pacote" in data
        assert isinstance(data["breakdown"], list)
        print(f"  ✓ JSON response: valor R$ {data['valor_calculado']:.2f}, {len(data['breakdown'])} fatores")
    finally:
        db.close()


def test_comissao_decaimento_ate_5pct():
    """Decaimento de comissão: tempo_sem_aceite alto reduz comissão até o piso de 5%."""
    db = SessionLocal()
    try:
        _criar_regra_precificacao(db, "Auxiliar de Limpeza", 150.00)
        # Forçar comissao_base alta para testar decaimento
        regra = db.query(RegraPrecificacao).filter(RegraPrecificacao.funcao == "Auxiliar de Limpeza").first()
        regra.comissao_base = 0.30
        regra.comissao_min = 0.05
        regra.comissao_max = 0.40
        db.commit()

        entrada = PrecificacaoInput(
            funcao="Auxiliar de Limpeza",
            data_vaga=date(2026, 12, 28),
            hora_entrada="09:00",
            hora_saida="17:00",
            nivel_funcao="auxiliar",
            insalubridade="nao",
            periculosidade="nao",
            risco_cliente="baixo",
            taxa_historica_aceite=1.0,
            margem_tributos_taxas=0.0,
            # Vaga aberta há 200 horas (~8.3 dias) → redução de 0.02 * (200/24) ≈ 0.1667
            tempo_sem_aceite_horas=200.0,
        )
        resultado = calcular_precificacao(db, entrada)

        # 0.30 - 0.1667 = 0.1333, ainda acima de 0.05
        # Com 400 horas: 0.30 - 0.02*(400/24) = 0.30 - 0.3333 → clamp 0.05
        # 200h dá 0.1333, não atinge 5%. Vamos verificar que é <= 0.30 e > 0.05
        assert 0.05 <= resultado.comissao_percentual <= 0.30, f"Esperado comissão entre 5% e 30%, got {resultado.comissao_percentual}"
        assert resultado.valor_comissao == round(resultado.valor_total_empresa * resultado.comissao_percentual, 2)
        assert resultado.valor_profissional == round(resultado.valor_total_empresa - resultado.valor_comissao, 2)
        print(f"  ✓ Comissão com decaimento (200h sem aceite): {resultado.comissao_percentual*100:.1f}%, comissão R$ {resultado.valor_comissao:.2f}, profissional R$ {resultado.valor_profissional:.2f}")

        # Agora forçar 400 horas para bater no piso de 5%
        entrada.tempo_sem_aceite_horas = 400.0
        resultado2 = calcular_precificacao(db, entrada)
        assert resultado2.comissao_percentual == 0.05, f"Esperado comissão 0.05 (piso), got {resultado2.comissao_percentual}"
        print(f"  ✓ Comissão no piso 5% (400h sem aceite): {resultado2.comissao_percentual*100:.0f}%")
    finally:
        db.close()


def test_comissao_teto_40pct():
    """Teto de comissão: comissao_base acima de 40% é limitada a 40%."""
    db = SessionLocal()
    try:
        _criar_regra_precificacao(db, "Técnico de Segurança", 280.00)
        regra = db.query(RegraPrecificacao).filter(RegraPrecificacao.funcao == "Técnico de Segurança").first()
        regra.comissao_base = 0.60  # acima do teto de 40%
        regra.comissao_min = 0.05
        regra.comissao_max = 0.40
        db.commit()

        entrada = PrecificacaoInput(
            funcao="Técnico de Segurança",
            data_vaga=date(2026, 12, 28),
            hora_entrada="09:00",
            hora_saida="17:00",
            nivel_funcao="especialista",
            insalubridade="nao",
            periculosidade="nao",
            risco_cliente="baixo",
            taxa_historica_aceite=1.0,
            margem_tributos_taxas=0.0,
            tempo_sem_aceite_horas=0.0,
        )
        resultado = calcular_precificacao(db, entrada)

        assert resultado.comissao_percentual == 0.40, f"Esperado comissão 0.40 (teto), got {resultado.comissao_percentual}"
        assert resultado.valor_comissao == round(resultado.valor_total_empresa * 0.40, 2)
        assert resultado.valor_profissional == round(resultado.valor_total_empresa * 0.60, 2)
        print(f"  ✓ Comissão no teto 40%: {resultado.comissao_percentual*100:.0f}%, comissão R$ {resultado.valor_comissao:.2f}, profissional R$ {resultado.valor_profissional:.2f}")
    finally:
        db.close()


def test_promocao_ativa():
    """Promoção ativa: aplica desconto percentual e reduz comissão proporcionalmente."""
    db = SessionLocal()
    try:
        _criar_regra_precificacao(db, "Copeira", 160.00)
        # Usar cupom único e limpar existentes para evitar conflito entre execuções
        cupom = f"PROMO_TEST_{int(datetime.now().timestamp())}"
        db.query(PromocaoPrecificacao).filter(PromocaoPrecificacao.codigo_cupom == cupom).delete()
        db.commit()
        # Criar promoção ativa de 15% para Copeira
        promocao = PromocaoPrecificacao(
            codigo_cupom=cupom,
            funcao="Copeira",
            cidade="São José dos Campos - SP",
            data_inicio=date(2026, 12, 1),
            data_fim=date(2026, 12, 31),
            desconto_percentual=0.15,
            ativo=True,
            pricing_version="1.0.0",
        )
        db.add(promocao)
        db.commit()

        entrada = PrecificacaoInput(
            funcao="Copeira",
            data_vaga=date(2026, 12, 15),
            hora_entrada="09:00",
            hora_saida="17:00",
            nivel_funcao="auxiliar",  # mult 1.00 para isolar
            insalubridade="nao",
            periculosidade="nao",
            risco_cliente="baixo",
            taxa_historica_aceite=1.0,
            margem_tributos_taxas=0.0,
            tempo_sem_aceite_horas=0.0,
        )
        resultado = calcular_precificacao(db, entrada)

        # valor_base = 160, sem adicionais → valor_final = 160
        # Com promoção 15%: 160 * 0.85 = 136
        assert resultado.promocao_aplicada == cupom, f"Esperado promoção {cupom}, got {resultado.promocao_aplicada}"
        assert abs(resultado.valor_total_empresa - 136.00) < 0.01, f"Esperado R$ 136.00 (com 15% desconto), got {resultado.valor_total_empresa:.2f}"
        # Comissão: 0.15 base * (1 - 0.15 promo) = 0.1275
        assert abs(resultado.comissao_percentual - 0.1275) < 0.001, f"Esperado comissão ~0.1275, got {resultado.comissao_percentual}"
        assert resultado.valor_comissao == round(resultado.valor_total_empresa * resultado.comissao_percentual, 2)
        assert resultado.valor_profissional == round(resultado.valor_total_empresa - resultado.valor_comissao, 2)
        print(f"  ✓ Promoção ativa: desconto 15%, valor empresa R$ {resultado.valor_total_empresa:.2f}, comissão {resultado.comissao_percentual*100:.2f}% (R$ {resultado.valor_comissao:.2f}), profissional R$ {resultado.valor_profissional:.2f}")
    finally:
        db.close()


# ============================================================================
# Execução dos testes
# ============================================================================

if __name__ == "__main__":
    import traceback

    testes = [
        ("Vaga diurna comum", test_vaga_diurna_comum),
        ("Vaga noturna domingo", test_vaga_noturna_domingo),
        ("Vaga urgente <6h", test_vaga_urgente_menos_6h),
        ("Baixa oferta profissionais", test_baixa_oferta_profissionais),
        ("Pacote multi-dia desconto", test_pacote_multi_dia_desconto),
        ("Piso mínimo", test_respeito_piso_minimo),
        ("Teto segurança", test_respeito_teto_seguranca),
        ("Breakdown auditoria", test_breakdown_auditoria),
        ("Cotar empresa pendente", test_cotar_acessivel_empresa_pendente),
        ("Publicar bloqueado pendente", test_publicar_bloqueado_empresa_pendente),
        ("Master super_admin acesso", test_master_super_admin_acesso_total),
        ("Cotar JSON response", test_cotar_json_response),
        ("Comissão decaimento 5%", test_comissao_decaimento_ate_5pct),
        ("Comissão teto 40%", test_comissao_teto_40pct),
        ("Promoção ativa", test_promocao_ativa),
    ]

    passed = 0
    failed = 0
    for nome, func in testes:
        try:
            func()
            passed += 1
        except Exception as e:
            failed += 1
            print(f"  ✗ {nome}: {e}")
            traceback.print_exc()

    print(f"\n{'='*60}")
    print(f"Resultados: {passed} passaram, {failed} falharam")
    print(f"{'='*60}")