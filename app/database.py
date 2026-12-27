import os
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./rm_express.db")

if DATABASE_URL.startswith("sqlite"):
    engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
else:
    engine = create_engine(DATABASE_URL)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def migrar_schema_sqlite(engine):
    """
    Helper idempotente de migração leve para SQLite.
    Verifica PRAGMA table_info(vagas) e executa ALTER TABLE caso faltem colunas de precificação ou localização.
    """
    if "sqlite" not in str(engine.url):
        return

    colunas_desejadas = {
        "valor_base": "FLOAT DEFAULT 150.0",
        "multiplicador_dinamico": "FLOAT DEFAULT 1.0",
        "valor_final": "FLOAT DEFAULT 150.0",
        "preco_calculado_em": "DATETIME",
        "numero": "VARCHAR(20)",
        "bairro": "VARCHAR(100)",
        "cep": "VARCHAR(20)",
        "hora_entrada": "VARCHAR(10) DEFAULT '08:00'",
        "hora_saida": "VARCHAR(10) DEFAULT '17:00'",
        "total_horas": "FLOAT DEFAULT 8.0",
        "valor_hora_base": "FLOAT DEFAULT 18.75",
        "taxa_cancelamento": "FLOAT DEFAULT 0.0",
        "lote_id": "VARCHAR(50)",
        "datas_vaga": "TEXT",
        "valor_por_diaria": "TEXT",
        "quantidade_diarias": "INTEGER",
        "data_inicial": "DATE",
        "data_final": "DATE",
    }

    try:
        with engine.connect() as conn:
            res = conn.execute(text("PRAGMA table_info(vagas);")).fetchall()
            if not res:
                return

            colunas_existentes = {col[1] for col in res}

            for col_nome, col_tipo in colunas_desejadas.items():
                if col_nome not in colunas_existentes:
                    try:
                        conn.execute(text(f"ALTER TABLE vagas ADD COLUMN {col_nome} {col_tipo};"))
                        conn.commit()
                        print(f"[Migração SQLite] Adicionada coluna '{col_nome}' na tabela vagas.")
                    except Exception as e:
                        print(f"[Migração SQLite] Aviso ao adicionar '{col_nome}': {e}")
    except Exception as e:
        print(f"[Migração SQLite Error]: {e}")


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
