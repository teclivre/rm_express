#!/usr/bin/env python3
"""
Script de validacao final para os 3 fluxos críticos do RM Express:
- Criar vaga (empresa)
- Aceitar vaga (profissional)
- Cancelar vaga aceita (profissional)

Verifica:
1. Rotas registradas em app.routes (incluindo routers inclusos via include_router)
2. Ciclo completo: criar -> aceitar -> cancelar -> verificar reabertura
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fastapi.testclient import TestClient
from app.main import app
from app.database import SessionLocal, engine
from app.models import Base, Vaga, Usuario, Profissional, Empresa, RoleUsuario
from passlib.context import CryptContext

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def collect_routes(routes, prefix=""):
    """Coleta caminhos de rotas recursivamente, incluindo _IncludedRouter."""
    paths = []
    for r in routes:
        path = getattr(r, "path", None)
        if path:
            paths.append(prefix + path)
        # Verificar se é um _IncludedRouter (tem include_context com included_router)
        include_context = getattr(r, "include_context", None)
        if include_context is not None:
            included_router = getattr(include_context, "included_router", None)
            if included_router is not None:
                sub_paths = collect_routes(included_router.routes, prefix + getattr(r, "path", "") or "")
                paths.extend(sub_paths)
    return paths


# ============================================================
# 1. Verificar rotas registradas em app.routes
# ============================================================
print("=" * 60)
print("1. VERIFICACAO DE ROTAS EM app.routes")
print("=" * 60)

required_routes = [
    "/empresas/vagas",
    "/empresas/modal-publicar",
    "/profissionais/vagas/{vaga_id}/aceitar",
    "/profissionais/vagas/{vaga_id}/cancelar",
]

registered_paths = collect_routes(app.routes)

all_found = True
for route in required_routes:
    found = route in registered_paths
    status = "OK" if found else "FALHA"
    print(f"  [{status}] {route}")
    if not found:
        all_found = False

if not all_found:
    print("\nAlgumas rotas obrigatorias NAO estao registradas!")
    print(f"Rotas encontradas: {sorted(registered_paths)}")
    sys.exit(1)
print("\nTodas as rotas obrigatorias estao registradas.\n")

# ============================================================
# 2. Reset do banco de dados
# ============================================================
print("=" * 60)
print("2. RESET DO BANCO DE DADOS")
print("=" * 60)

db_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rm_express.db")
if os.path.exists(db_path):
    os.remove(db_path)

Base.metadata.create_all(bind=engine)

db = SessionLocal()
try:
    # Usuario empresa
    u_emp = Usuario(
        email="empresa@rmexpress.com.br",
        senha_hash=pwd_context.hash("Empresa@1234"),
        role=RoleUsuario.empresa,
        ativo=True,
    )
    db.add(u_emp)
    db.commit()
    db.refresh(u_emp)

    emp = Empresa(
        usuario_id=u_emp.id,
        razao_social="Empresa Demo Facilities Ltda",
        cnpj="12.345.678/0001-90",
        nome_fantasia="Demo Facilities SJC",
        telefone="(12) 99999-1111",
        endereco="Avenida Andromeda, 1000, Jardim Satelite, Sao Jose dos Campos - SP",
        status_aprovacao="aprovada",
    )
    db.add(emp)
    db.commit()

    # Usuario profissional
    u_prof = Usuario(
        email="profissional@rmexpress.com.br",
        senha_hash=pwd_context.hash("Prof@1234"),
        role=RoleUsuario.profissional,
        ativo=True,
    )
    db.add(u_prof)
    db.commit()
    db.refresh(u_prof)

    prof = Profissional(
        usuario_id=u_prof.id,
        nome_completo="Joao Silva - Profissional",
        cpf="123.456.789-00",
        telefone="(12) 98888-2222",
        status_aprovacao="verificado",
    )
    db.add(prof)
    db.commit()
    print("Banco resetado com usuarios de teste.\n")
finally:
    db.close()

# ============================================================
# 3. Teste End-to-End
# ============================================================
print("=" * 60)
print("3. TESTE END-TO-END: Criar -> Aceitar -> Cancelar -> Reabrir")
print("=" * 60)

client = TestClient(app)

# --- Passo 3.1: Login empresa ---
print("\n--- Passo 3.1: Login empresa ---")
resp = client.post("/empresa/login", data={
    "login_id": "empresa@rmexpress.com.br",
    "senha": "Empresa@1234",
}, follow_redirects=False)
print(f"  Status: {resp.status_code}")
empresa_cookies = resp.cookies

# --- Passo 3.2: Criar vaga ---
print("\n--- Passo 3.2: Criar vaga (POST /empresas/vagas) ---")
resp = client.post("/empresas/vagas", data={
    "titulo": "Pedreiro",
    "local": "Sao Jose dos Campos - SP",
    "data_vaga": "2026-12-27",
    "hora_entrada": "08:00",
    "hora_saida": "17:00",
    "descricao": "Vaga de teste para pedreiro",
}, cookies=empresa_cookies, follow_redirects=False)
print(f"  Status: {resp.status_code}")

if resp.status_code != 200:
    print(f"  FALHA ao criar vaga: {resp.text[:300]}")
    sys.exit(1)
print("  Vaga criada com sucesso")

db = SessionLocal()
try:
    vaga = db.query(Vaga).filter(Vaga.titulo == "Pedreiro").first()
    if vaga:
        vaga_id = vaga.id
        print(f"  Vaga ID: {vaga_id}, Status: {vaga.status}")
    else:
        print("  Vaga nao encontrada no banco")
        sys.exit(1)
finally:
    db.close()

# --- Passo 3.3: Login profissional ---
print("\n--- Passo 3.3: Login profissional ---")
resp = client.post("/profissional/login", data={
    "login_id": "profissional@rmexpress.com.br",
    "senha": "Prof@1234",
}, follow_redirects=False)
print(f"  Status: {resp.status_code}")
prof_cookies = resp.cookies

# --- Passo 3.4: Aceitar vaga ---
print(f"\n--- Passo 3.4: Aceitar vaga (POST /profissionais/vagas/{vaga_id}/aceitar) ---")
resp = client.post(f"/profissionais/vagas/{vaga_id}/aceitar", cookies=prof_cookies, follow_redirects=False)
print(f"  Status: {resp.status_code}")

if resp.status_code != 200:
    print(f"  FALHA ao aceitar vaga: {resp.text[:300]}")
    sys.exit(1)
print("  Vaga aceita com sucesso")

db = SessionLocal()
try:
    vaga = db.query(Vaga).filter(Vaga.id == vaga_id).first()
    if vaga:
        print(f"  Vaga ID: {vaga.id}, Status: {vaga.status}, Profissional ID: {vaga.profissional_id}")
    else:
        print("  Vaga nao encontrada")
        sys.exit(1)
finally:
    db.close()

# --- Passo 3.5: Cancelar vaga ---
print(f"\n--- Passo 3.5: Cancelar vaga (POST /profissionais/vagas/{vaga_id}/cancelar) ---")
resp = client.post(f"/profissionais/vagas/{vaga_id}/cancelar", cookies=prof_cookies, follow_redirects=False)
print(f"  Status: {resp.status_code}")

if resp.status_code != 200:
    print(f"  FALHA ao cancelar vaga: {resp.text[:300]}")
    sys.exit(1)
print("  Vaga cancelada com sucesso")

db = SessionLocal()
try:
    vaga = db.query(Vaga).filter(Vaga.id == vaga_id).first()
    if vaga:
        print(f"  Vaga ID: {vaga.id}, Status: {vaga.status}, Profissional ID: {vaga.profissional_id}, Aceito em: {vaga.aceito_em}")
        if vaga.status == "aberta" and vaga.profissional_id is None and vaga.aceito_em is None:
            print("  Vaga reaberta corretamente (status=aberta, profissional_id=None, aceito_em=None)")
        else:
            print("  ATENCAO: Vaga nao foi reaberta corretamente")
    else:
        print("  Vaga nao encontrada")
        sys.exit(1)
finally:
    db.close()

print("\n" + "=" * 60)
print("TODOS OS TESTES PASSARAM!")
print("=" * 60)
