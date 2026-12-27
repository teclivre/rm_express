#!/usr/bin/env python3
"""
Script de reset completo do banco de dados RM Express.
Apaga TODAS as tabelas, recria do zero e executa o seed de usuários de teste.

ATENÇÃO: Isto apaga definitivamente todos os dados do banco (rm_express.db).
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from passlib.context import CryptContext
from sqlalchemy.orm import Session

from app.database import engine, SessionLocal
from app.models import Base, Usuario, Empresa, Profissional, RoleUsuario


pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

ADMIN_EMAIL = "admin@rmexpress.com.br"
ADMIN_PASSWORD = os.getenv("ADMIN_INITIAL_PASSWORD", "Admin@RM2026")

TEST_USERS = [
    {"email": "operacional@rmexpress.com.br", "senha": "Oper@1234", "role": RoleUsuario.operacional},
    {"email": "financeiro@rmexpress.com.br", "senha": "Finan@1234", "role": RoleUsuario.financeiro},
    {"email": "comercial@rmexpress.com.br", "senha": "Comerc@1234", "role": RoleUsuario.comercial},
]


def hash_senha(senha: str) -> str:
    return pwd_context.hash(senha)


def usuario_existe(db: Session, email: str) -> bool:
    return db.query(Usuario).filter(Usuario.email == email).first() is not None


def criar_usuario(db: Session, email: str, senha: str, role: RoleUsuario) -> Usuario:
    usuario = Usuario(
        email=email,
        senha_hash=hash_senha(senha),
        role=role,
        ativo=True,
    )
    db.add(usuario)
    db.commit()
    db.refresh(usuario)
    return usuario


def main() -> None:
    print(">>> RESET COMPLETO DO BANCO DE DADOS RM Express")
    print(">>> Isto apagará TODOS os dados existentes.\n")

    confirmacao = input("Digite 'CONFIRMAR' para prosseguir: ").strip()
    if confirmacao != "CONFIRMAR":
        print(">>> Operação cancelada.")
        return

    db_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rm_express.db")

    # 1. Remove o arquivo do banco (se existir)
    if os.path.exists(db_path):
        os.remove(db_path)
        print(f">>> Banco de dados removido: {db_path}")
    else:
        print(f">>> Nenhum banco de dados encontrado em: {db_path}")

    # 2. Recria todas as tabelas
    print(">>> Criando tabelas...")
    Base.metadata.create_all(bind=engine)
    print("    Tabelas criadas com sucesso.")

    # 3. Executa o seed
    db: Session = SessionLocal()
    try:
        # Super admin inicial
        if not usuario_existe(db, ADMIN_EMAIL):
            criar_usuario(db, ADMIN_EMAIL, ADMIN_PASSWORD, RoleUsuario.super_admin)
            print(f">>> Super admin criado: {ADMIN_EMAIL}")
        else:
            print(f">>> Super admin já existe: {ADMIN_EMAIL}")

        # Usuários internos de gestão
        for u in TEST_USERS:
            if not usuario_existe(db, u["email"]):
                criar_usuario(db, u["email"], u["senha"], u["role"])
                print(f">>> Usuário interno criado: {u['email']} (role={u['role'].value})")

        # Empresa de Teste
        empresa_email = "empresa@rmexpress.com.br"
        if not usuario_existe(db, empresa_email):
            u_emp = criar_usuario(db, empresa_email, "Empresa@1234", RoleUsuario.empresa)
            emp = Empresa(
                usuario_id=u_emp.id,
                razao_social="Empresa Demo Facilities Ltda",
                cnpj="12.345.678/0001-90",
                nome_fantasia="Demo Facilities SJC",
                telefone="(12) 99999-1111",
                endereco="Avenida Andrômeda, 1000, Jardim Satélite, São José dos Campos - SP",
                status_aprovacao="aprovada",
            )
            db.add(emp)
            db.commit()
            print(f">>> Empresa de teste criada: {empresa_email} (CNPJ: 12.345.678/0001-90)")
        else:
            print(f">>> Empresa já existe: {empresa_email}")

        # Profissional de Teste
        prof_email = "profissional@rmexpress.com.br"
        if not usuario_existe(db, prof_email):
            u_prof = criar_usuario(db, prof_email, "Prof@1234", RoleUsuario.profissional)
        else:
            u_prof = db.query(Usuario).filter(Usuario.email == prof_email).first()

        prof = db.query(Profissional).filter(Profissional.usuario_id == u_prof.id).first()
        if not prof:
            prof = Profissional(
                usuario_id=u_prof.id,
                nome_completo="João Silva - Profissional",
                cpf="123.456.789-00",
                telefone="(12) 98888-2222",
                status_aprovacao="verificado",
            )
            db.add(prof)
            db.commit()
            print(f">>> Profissional de teste criado: {prof_email} (CPF: 123.456.789-00)")
        else:
            print(f">>> Profissional já existe: {prof_email}")

        print("\n>>> Reset concluído com sucesso!")
        print("\nCredenciais de teste:")
        print(f"  Admin:       {ADMIN_EMAIL} / {ADMIN_PASSWORD}")
        print(f"  Empresa:     empresa@rmexpress.com.br / Empresa@1234")
        print(f"  Profissional: profissional@rmexpress.com.br / Prof@1234")

    finally:
        db.close()


if __name__ == "__main__":
    main()