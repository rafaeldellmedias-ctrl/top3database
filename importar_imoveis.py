"""
Importa imóveis da API Top3 para um banco PostgreSQL.

Uso:
    python importar_imoveis.py                   # todas as páginas + detalhe do que mudou
    python importar_imoveis.py --page 5          # só a página 5
    python importar_imoveis.py --from-page 10    # da página 10 até a última
    python importar_imoveis.py --sem-detalhe     # só a listagem (rápido)
    python importar_imoveis.py --forcar-detalhe  # busca de novo o detalhe de todos
    python importar_imoveis.py --manter-removidos  # não apaga os que saíram do site

Etapas:
    1. Listagem (/imoveis): resumo de cada imóvel -> coluna imoveis.dados
    2. Detalhe (/imoveis/{id}) -> coluna imoveis.detalhe. Só busca os imóveis sem detalhe ou
       cuja data_atualizacao mudou desde a última busca. Grava um imóvel por vez: se for
       interrompido, continua de onde parou.
    3. Remoção (/imoveis/ids): numa execução completa (sem --page/--from-page), apaga do banco
       os imóveis que não existem mais na API. O cascade apaga também as linhas deles em
       imoveis_detalhados e imoveis_fotos.

As fotos ficam em importar_fotos.py; a coluna imoveis.fotos não é mexida aqui.

Configuração (variáveis de ambiente ou arquivo .env):
    TOP3_API_KEY   chave enviada no header X-Top3-Api-Key
    DATABASE_URL   ex.: postgresql://usuario:senha@localhost:5432/imoveis
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

# Usa os certificados do sistema operacional: o servidor da API não envia o
# certificado intermediário e o requests falhava com CERTIFICATE_VERIFY_FAILED.
import truststore

truststore.inject_into_ssl()

import psycopg  # noqa: E402
import requests  # noqa: E402
from dotenv import load_dotenv  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402

API_URL = "https://top3agenciamentos.com.br/wp-json/top3/v1"
MAX_PER_PAGE = 50  # a API ignora valores maiores
MAX_TENTATIVAS = 5

CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS imoveis (
    id             BIGINT PRIMARY KEY,
    dados          JSONB       NOT NULL,
    importado_em   TIMESTAMPTZ NOT NULL DEFAULT now(),
    atualizado_em  TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE imoveis ADD COLUMN IF NOT EXISTS detalhe    JSONB;
ALTER TABLE imoveis ADD COLUMN IF NOT EXISTS fotos      JSONB;
ALTER TABLE imoveis ADD COLUMN IF NOT EXISTS detalhe_em TIMESTAMPTZ;
"""

UPSERT_SQL = """
INSERT INTO imoveis (id, dados)
VALUES (%s, %s)
ON CONFLICT (id) DO UPDATE
    SET dados = EXCLUDED.dados,
        atualizado_em = now();
"""

PENDENTES_SQL = """
SELECT id FROM imoveis
WHERE id = ANY(%(ids)s)
  AND (%(forcar)s
       OR detalhe IS NULL
       OR detalhe ->> 'data_atualizacao' IS DISTINCT FROM dados ->> 'data_atualizacao')
ORDER BY id;
"""

SALVAR_DETALHE_SQL = """
UPDATE imoveis SET detalhe = %s, detalhe_em = now() WHERE id = %s;
"""

REMOVER_SQL = """
DELETE FROM imoveis WHERE NOT (id = ANY(%s)) RETURNING id, dados ->> 'titulo';
"""


def ler_config():
    """Lê o .env e devolve (sessão HTTP com a chave da API, URL do banco)."""
    load_dotenv(Path(__file__).with_name(".env"))
    api_key = os.getenv("TOP3_API_KEY")
    db_url = os.getenv("DATABASE_URL")
    if not api_key or not db_url:
        sys.exit("Defina TOP3_API_KEY e DATABASE_URL (no ambiente ou no arquivo .env).")
    session = requests.Session()
    session.headers.update({"X-Top3-Api-Key": api_key, "Accept": "application/json"})
    # Aceita também URLs no formato JDBC (jdbc:postgresql://...)
    return session, db_url.removeprefix("jdbc:")


def esperar_limite(resp):
    """Respeita o rate limit da API (X-RateLimit-*). Dorme até o reset se a cota acabou."""
    restante = resp.headers.get("X-RateLimit-Remaining", "")
    reset = resp.headers.get("X-RateLimit-Reset", "")
    if resp.status_code != 429 and (not restante.isdigit() or int(restante) > 0):
        return
    if resp.headers.get("Retry-After", "").isdigit():
        espera = int(resp.headers["Retry-After"])
    elif reset.isdigit():
        espera = int(reset) - time.time()
    else:
        espera = 10
    espera = min(max(espera, 0) + 1, 120)
    if espera > 3:
        print(f"  limite de requisições atingido, aguardando {espera:.0f}s...")
    time.sleep(espera)


def requisitar(session, rota, params=None):
    """GET na API com rate limit e novas tentativas. Retorna (resposta, json); json é None em 404."""
    for tentativa in range(1, MAX_TENTATIVAS + 1):
        try:
            resp = session.get(API_URL + rota, params=params, timeout=30)
        except (requests.ConnectionError, requests.Timeout) as e:
            if tentativa == MAX_TENTATIVAS:
                raise
            print(f"  erro de conexão em {rota} ({e.__class__.__name__}), tentando de novo...")
            time.sleep(2 * tentativa)
            continue
        esperar_limite(resp)
        if resp.status_code == 429 or resp.status_code >= 500:
            if tentativa == MAX_TENTATIVAS:
                resp.raise_for_status()
            if resp.status_code >= 500:
                time.sleep(2 * tentativa)
            continue
        break
    if resp.status_code == 404:
        return resp, None
    resp.raise_for_status()
    # A API devolve o JSON com BOM (﻿) no início; utf-8-sig remove isso.
    return resp, json.loads(resp.content.decode("utf-8-sig"))


def desembrulhar(payload):
    """As rotas de um imóvel respondem {"data": {...}}; devolve o objeto de dentro."""
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        return payload["data"]
    return payload


def buscar_pagina(session, page, per_page, orderby, order):
    """Busca uma página da listagem. Retorna (lista_de_imoveis, total_de_paginas)."""
    resp, payload = requisitar(
        session, "/imoveis", {"page": page, "per_page": per_page, "orderby": orderby, "order": order}
    )
    if payload is None:
        return [], None

    # A API pode devolver uma lista direta ou um objeto envelopando a lista.
    if isinstance(payload, list):
        itens = payload
    elif isinstance(payload, dict):
        itens = next(
            (payload[k] for k in ("data", "imoveis", "items", "results") if isinstance(payload.get(k), list)),
            None,
        )
        if itens is None:
            raise ValueError(f"Formato de resposta inesperado. Chaves: {list(payload)}")
    else:
        raise ValueError(f"Formato de resposta inesperado: {type(payload).__name__}")

    total_paginas = resp.headers.get("X-WP-TotalPages")
    if total_paginas is None and isinstance(payload, dict):
        meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else payload
        total_paginas = meta.get("total_pages") or meta.get("pages")
    return itens, int(total_paginas) if total_paginas else None


def extrair_id(imovel):
    for chave in ("id", "ID", "codigo", "post_id"):
        if imovel.get(chave) is not None:
            return int(imovel[chave])
    raise ValueError(f"Imóvel sem campo de id reconhecido. Chaves: {list(imovel)}")


def salvar(conn, imoveis):
    with conn.cursor() as cur:
        cur.executemany(UPSERT_SQL, [(extrair_id(i), Jsonb(i)) for i in imoveis])
    conn.commit()


def importar_listagem(conn, session, args, per_page):
    """Etapa 1: percorre a listagem e grava o resumo. Retorna os ids vistos."""
    uma_pagina = args.page is not None
    page = args.page if uma_pagina else args.from_page
    total_salvos = 0
    ids_vistos = set()
    while True:
        imoveis, total_paginas = buscar_pagina(session, page, per_page, args.orderby, args.order)
        if not imoveis:
            break
        salvar(conn, imoveis)
        total_salvos += len(imoveis)
        novos = {extrair_id(i) for i in imoveis} - ids_vistos
        ids_vistos |= novos
        print(f"Página {page}" + (f"/{total_paginas}" if total_paginas else "") + f": {len(imoveis)} imóveis salvos")

        if uma_pagina or (total_paginas and page >= total_paginas):
            break
        if not novos:
            # Proteção: a API repetiu uma página inteira; evita laço infinito.
            print("Página repetida pela API; encerrando.")
            break
        page += 1

    print(f"Listagem: {total_salvos} imóveis gravados ({len(ids_vistos)} distintos) na tabela 'imoveis'.")
    return ids_vistos


def importar_detalhes(conn, session, ids, forcar):
    """Etapa 2: busca o detalhe dos imóveis novos ou alterados."""
    pendentes = [r[0] for r in conn.execute(PENDENTES_SQL, {"ids": list(ids), "forcar": forcar})]
    if not pendentes:
        print("Detalhe: tudo em dia.")
        return
    minutos = len(pendentes) / 0.5 / 60  # 1 requisição por imóvel, ~0,5 req/s
    print(f"Detalhe: {len(pendentes)} imóveis a buscar (cerca de {minutos:.0f} min).")

    ok = sem_detalhe = 0
    for n, imovel_id in enumerate(pendentes, 1):
        _, detalhe = requisitar(session, f"/imoveis/{imovel_id}")
        if detalhe is None:
            sem_detalhe += 1
            print(f"  [{n}/{len(pendentes)}] imóvel {imovel_id}: não encontrado na API, pulando")
            continue
        conn.execute(SALVAR_DETALHE_SQL, (Jsonb(desembrulhar(detalhe)), imovel_id))
        conn.commit()
        ok += 1
        if n % 25 == 0 or n == len(pendentes):
            print(f"  [{n}/{len(pendentes)}] detalhes gravados")

    print(f"Detalhe: {ok} imóveis atualizados" + (f", {sem_detalhe} não encontrados" if sem_detalhe else "") + ".")


def remover_saidos(conn, session):
    """Etapa 3: apaga do banco os imóveis que não estão mais em /imoveis/ids."""
    _, payload = requisitar(session, "/imoveis/ids")
    ids = payload.get("data") if isinstance(payload, dict) else payload
    total = payload.get("total") if isinstance(payload, dict) else None
    if not isinstance(ids, list) or not ids or (total is not None and int(total) != len(ids)):
        print("Remoção: /imoveis/ids não devolveu a lista completa; nada foi removido.")
        return
    no_banco = conn.execute("SELECT count(*) FROM imoveis").fetchone()[0]
    if len(ids) < no_banco * 0.5:
        print(f"Remoção: a API listou só {len(ids)} ids para {no_banco} no banco; por segurança nada foi removido.")
        return
    removidos = conn.execute(REMOVER_SQL, ([int(i) for i in ids],)).fetchall()
    conn.commit()
    if not removidos:
        print("Remoção: nenhum imóvel saiu do site.")
        return
    print(f"Remoção: {len(removidos)} imóveis saíram do site e foram apagados do banco:")
    for imovel_id, titulo in removidos:
        print(f"  {imovel_id}  {titulo}")


def main():
    parser = argparse.ArgumentParser(description="Importa imóveis da API Top3 para o PostgreSQL.")
    grupo = parser.add_mutually_exclusive_group()
    grupo.add_argument("--page", type=int, help="importa só esta página")
    grupo.add_argument("--from-page", type=int, default=1, help="primeira página (padrão: 1); segue até a última")
    parser.add_argument("--per-page", type=int, default=MAX_PER_PAGE, help=f"itens por página (máx. {MAX_PER_PAGE})")
    parser.add_argument("--orderby", default="date")
    parser.add_argument("--order", default="DESC")
    detalhe = parser.add_mutually_exclusive_group()
    detalhe.add_argument("--sem-detalhe", action="store_true", help="não busca o detalhe")
    detalhe.add_argument("--forcar-detalhe", action="store_true", help="busca o detalhe de todos, mesmo sem mudança")
    parser.add_argument("--manter-removidos", action="store_true", help="não apaga os imóveis que saíram do site")
    args = parser.parse_args()
    per_page = min(args.per_page, MAX_PER_PAGE)
    execucao_completa = args.page is None and args.from_page == 1

    session, db_url = ler_config()

    with psycopg.connect(db_url) as conn:
        conn.execute(CREATE_TABLE_SQL)
        conn.commit()

        ids = importar_listagem(conn, session, args, per_page)
        if execucao_completa and not args.manter_removidos:
            remover_saidos(conn, session)
        if not args.sem_detalhe:
            importar_detalhes(conn, session, ids, args.forcar_detalhe)

    print("Concluído. Depois rode 'python importar_fotos.py' e 'python gerar_tabela_imoveis.py'.")


if __name__ == "__main__":
    main()
