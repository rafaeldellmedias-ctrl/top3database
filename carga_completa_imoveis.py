"""
Carga completa: apaga os dados da tabela 'imoveis' e importa tudo de novo da API Top3, do zero.
A tabela não é apagada: só as linhas (TRUNCATE); colunas, chave e ligações continuam.

Uso:
    python carga_completa_imoveis.py                 # listagem + detalhe de todos (cerca de 40 min)
    python carga_completa_imoveis.py --sem-detalhe   # só a listagem (menos de 1 min)

Diferente de importar_imoveis.py, que só busca o que mudou, este script não olha o que já está
no banco:
    1. Percorre todas as páginas da listagem (/imoveis) -> coluna imoveis.dados
    2. Busca o detalhe (/imoveis/{id}) de TODOS os imóveis -> coluna imoveis.detalhe
    3. Só com tudo baixado, numa única transação: apaga as linhas (TRUNCATE imoveis CASCADE)
       e insere tudo.

Tudo fica em memória até a etapa 3: se a API falhar ou o script for interrompido no meio, o
banco continua exatamente como estava. Em compensação não há retomada: rodar de novo começa do 0.

O CASCADE apaga também as linhas (não as tabelas) de imoveis_detalhados e imoveis_fotos, e a coluna imoveis.fotos volta
vazia. Depois da carga rode:
    python importar_fotos.py         # busca as fotos de todos de novo (cerca de 40 min)
    python baixar_fotos.py           # baixa só os arquivos que ainda não estão na pasta
    python gerar_tabela_imoveis.py

Configuração (variáveis de ambiente ou arquivo .env): TOP3_API_KEY e DATABASE_URL,
as mesmas de importar_imoveis.py.
"""

import argparse
import time
from datetime import datetime, timezone

import psycopg
from psycopg.types.json import Jsonb

from importar_imoveis import (
    CREATE_TABLE_SQL,
    MAX_PER_PAGE,
    buscar_pagina,
    desembrulhar,
    extrair_id,
    ler_config,
    requisitar,
)

INSERIR_SQL = """
INSERT INTO imoveis (id, dados, detalhe, detalhe_em) VALUES (%s, %s, %s, %s);
"""


def baixar_listagem(session):
    """Etapa 1: percorre todas as páginas. Retorna {id: resumo do imóvel}."""
    imoveis = {}
    page = 1
    while True:
        itens, total_paginas = buscar_pagina(session, page, MAX_PER_PAGE, "date", "DESC")
        if not itens:
            break
        novos = 0
        for item in itens:
            imovel_id = extrair_id(item)
            novos += imovel_id not in imoveis
            imoveis[imovel_id] = item
        print(f"Página {page}" + (f"/{total_paginas}" if total_paginas else "") + f": {len(itens)} imóveis")

        if total_paginas and page >= total_paginas:
            break
        if not novos:
            # Proteção: a API repetiu uma página inteira; evita laço infinito.
            print("Página repetida pela API; encerrando a listagem.")
            break
        page += 1

    print(f"Listagem: {len(imoveis)} imóveis distintos.")
    return imoveis


def conferir_ids(session, imoveis):
    """Compara a listagem com /imoveis/ids e avisa se algum imóvel ficou de fora (só informa)."""
    _, payload = requisitar(session, "/imoveis/ids")
    ids = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(ids, list):
        print("Conferência: /imoveis/ids não respondeu; seguindo só com a listagem.")
        return
    ids = {int(i) for i in ids}
    faltando = sorted(ids - imoveis.keys())
    sobrando = sorted(imoveis.keys() - ids)
    if not faltando and not sobrando:
        print(f"Conferência: listagem bate com /imoveis/ids ({len(ids)} imóveis).")
        return
    if faltando:
        print(f"Aviso: {len(faltando)} ids de /imoveis/ids não vieram na listagem: {faltando[:20]}")
    if sobrando:
        print(f"Aviso: {len(sobrando)} imóveis da listagem não estão em /imoveis/ids: {sobrando[:20]}")
    print("  (costuma ser um imóvel editado durante a carga; a próxima execução acerta)")


def baixar_detalhes(session, ids):
    """Etapa 2: busca o detalhe de todos. Retorna {id: detalhe}; os não encontrados ficam de fora."""
    print(f"Detalhe: {len(ids)} imóveis a buscar (cerca de {len(ids) / 0.5 / 60:.0f} min).")
    detalhes = {}
    inicio = time.monotonic()
    for n, imovel_id in enumerate(ids, 1):
        _, detalhe = requisitar(session, f"/imoveis/{imovel_id}")
        if detalhe is None:
            print(f"  [{n}/{len(ids)}] imóvel {imovel_id}: não encontrado na API, fica sem detalhe")
        else:
            detalhes[imovel_id] = desembrulhar(detalhe)
        if n % 25 == 0 or n == len(ids):
            restante = (time.monotonic() - inicio) / n * (len(ids) - n) / 60
            print(f"  [{n}/{len(ids)}] detalhes baixados" + (f", faltam cerca de {restante:.0f} min" if n < len(ids) else ""))
    nao_encontrados = len(ids) - len(detalhes)
    print(f"Detalhe: {len(detalhes)} baixados" + (f", {nao_encontrados} não encontrados" if nao_encontrados else "") + ".")
    return detalhes


def gravar(conn, imoveis, detalhes):
    """Etapa 3: apaga as linhas da tabela (não a tabela) e grava tudo, numa transação só."""
    agora = datetime.now(timezone.utc)
    linhas = [
        (
            imovel_id,
            Jsonb(dados),
            Jsonb(detalhes[imovel_id]) if imovel_id in detalhes else None,
            agora if imovel_id in detalhes else None,
        )
        for imovel_id, dados in sorted(imoveis.items())
    ]
    with conn.cursor() as cur:
        antes = cur.execute("SELECT count(*) FROM imoveis").fetchone()[0]
        cur.execute("TRUNCATE imoveis CASCADE")
        cur.executemany(INSERIR_SQL, linhas)
    conn.commit()
    print(f"Banco: tabela 'imoveis' carregada do zero ({antes} linhas apagadas, {len(linhas)} gravadas).")


def main():
    parser = argparse.ArgumentParser(description="Apaga os dados da tabela 'imoveis' (não a tabela) e importa tudo de novo da API Top3.")
    parser.add_argument("--sem-detalhe", action="store_true", help="grava só a listagem, sem o detalhe (rápido)")
    args = parser.parse_args()

    session, db_url = ler_config()

    imoveis = baixar_listagem(session)
    if not imoveis:
        raise SystemExit("A listagem veio vazia; por segurança o banco não foi alterado.")
    conferir_ids(session, imoveis)
    detalhes = {} if args.sem_detalhe else baixar_detalhes(session, sorted(imoveis))

    with psycopg.connect(db_url) as conn:
        conn.execute(CREATE_TABLE_SQL)
        conn.commit()
        gravar(conn, imoveis, detalhes)

    print("Concluído. Depois rode 'python importar_fotos.py', 'python baixar_fotos.py' "
          "e 'python gerar_tabela_imoveis.py'.")


if __name__ == "__main__":
    main()
