"""
Baixa as URLs das fotos de cada imóvel (/imoveis/{id}/fotos) e monta a tabela
'imoveis_fotos', com uma linha por foto (capa, galeria e stories).

Aqui só os links (que são públicos e abrem sem chave). Os arquivos das imagens são
baixados por baixar_fotos.py, no caminho da coluna 'arquivo'.

Uso:
    python importar_fotos.py              # busca as fotos dos imóveis novos ou alterados
    python importar_fotos.py --forcar     # busca de novo as fotos de todos
    python importar_fotos.py --sem-baixar # só remonta a tabela com o que já está no banco

Rode depois de importar_imoveis.py: é ele que traz a lista de imóveis e a data de
atualização de cada um. As fotos de um imóvel são buscadas de novo quando essa data
muda. Grava um imóvel por vez: se for interrompido, continua de onde parou.

Configuração (variáveis de ambiente ou arquivo .env):
    TOP3_API_KEY   chave enviada no header X-Top3-Api-Key
    DATABASE_URL   ex.: postgresql://usuario:senha@localhost:5432/imoveis
"""

import argparse

import psycopg
from psycopg.types.json import Jsonb

from importar_imoveis import desembrulhar, ler_config, requisitar

TABELA = "imoveis_fotos"

PREPARAR_SQL = """
ALTER TABLE imoveis ADD COLUMN IF NOT EXISTS fotos             JSONB;
ALTER TABLE imoveis ADD COLUMN IF NOT EXISTS fotos_em          TIMESTAMPTZ;
ALTER TABLE imoveis ADD COLUMN IF NOT EXISTS fotos_atualizacao TEXT;  -- data_atualizacao do imóvel quando as fotos foram buscadas

-- Fotos baixadas pela primeira versão de importar_imoveis.py, junto com o detalhe:
-- valem para a mesma data_atualizacao do detalhe.
UPDATE imoveis
SET fotos_atualizacao = detalhe ->> 'data_atualizacao', fotos_em = detalhe_em
WHERE fotos IS NOT NULL AND fotos_atualizacao IS NULL AND detalhe IS NOT NULL;
"""

PENDENTES_SQL = """
SELECT id FROM imoveis
WHERE %(forcar)s
   OR fotos IS NULL
   OR fotos_atualizacao IS DISTINCT FROM dados ->> 'data_atualizacao'
ORDER BY id;
"""

SALVAR_SQL = """
UPDATE imoveis
SET fotos = %s, fotos_em = now(), fotos_atualizacao = dados ->> 'data_atualizacao'
WHERE id = %s;
"""

CREATE_TABLE_SQL = f"""
CREATE TABLE IF NOT EXISTS {TABELA} (
    imovel_id      BIGINT  NOT NULL REFERENCES imoveis (id) ON DELETE CASCADE,
    tipo           TEXT    NOT NULL,  -- capa, galeria ou story
    posicao        INTEGER NOT NULL,  -- ordem na galeria (a capa é 1)
    foto_id        BIGINT,
    alt            TEXT,
    url            TEXT,
    url_thumbnail  TEXT,
    url_medium     TEXT,
    url_large      TEXT,
    largura        INTEGER,
    altura         INTEGER,
    arquivo        TEXT,              -- onde baixar_fotos.py guarda a foto (relativo à pasta dos scripts)
    PRIMARY KEY (imovel_id, tipo, posicao)
);
ALTER TABLE {TABELA} ADD COLUMN IF NOT EXISTS arquivo TEXT;
CREATE INDEX IF NOT EXISTS {TABELA}_foto_idx ON {TABELA} (foto_id);
"""


def _lista(chave, tipo):
    return f"""
        SELECT '{tipo}', g.ordem::int, g.foto
        FROM jsonb_array_elements(
            CASE WHEN jsonb_typeof(i.fotos -> '{chave}') = 'array' THEN i.fotos -> '{chave}' ELSE '[]' END
        ) WITH ORDINALITY AS g(foto, ordem)"""


def _inteiro(expr, tipo="int"):
    return f"CASE WHEN jsonb_typeof({expr}) = 'number' THEN ({expr})::text::numeric::{tipo} END"


# Remonta a tabela inteira a partir de imoveis.fotos (na mesma transação: nunca fica pela metade).
MONTAR_SQL = f"""
DELETE FROM {TABELA};
INSERT INTO {TABELA}
    (imovel_id, tipo, posicao, foto_id, alt, url, url_thumbnail, url_medium, url_large, largura, altura)
SELECT i.id, f.tipo, f.posicao,
       {_inteiro("f.foto -> 'id'", "bigint")},
       NULLIF(btrim(f.foto ->> 'alt'), ''),
       COALESCE(NULLIF(f.foto ->> 'url', ''), NULLIF(f.foto #>> '{{sizes,full,url}}', '')),
       NULLIF(f.foto #>> '{{sizes,thumbnail,url}}', ''),
       NULLIF(f.foto #>> '{{sizes,medium,url}}', ''),
       NULLIF(f.foto #>> '{{sizes,large,url}}', ''),
       {_inteiro("f.foto #> '{sizes,full,w}'")},
       {_inteiro("f.foto #> '{sizes,full,h}'")}
FROM imoveis i
CROSS JOIN LATERAL (
        SELECT 'capa' AS tipo, 1 AS posicao, i.fotos -> 'capa' AS foto
        WHERE jsonb_typeof(i.fotos -> 'capa') = 'object'
    UNION ALL {_lista("galeria_de_imagens", "galeria")}
    UNION ALL {_lista("galeria_de_stories", "story")}
) f
WHERE i.fotos IS NOT NULL AND jsonb_typeof(f.foto) = 'object';

-- Caminho do arquivo: fotos/<imovel_id>/<foto_id>-<nome do arquivo no site>.
-- Capa e galeria com a mesma foto apontam para o mesmo arquivo (baixado uma vez só).
UPDATE {TABELA} f
SET arquivo = 'fotos/' || f.imovel_id || '/' || COALESCE(f.foto_id || '-', '') || n.nome
FROM (
    SELECT imovel_id, tipo, posicao,
           CASE WHEN length(base) = 0 THEN 'foto'
                WHEN length(base) > 100 THEN left(base, 80) || '_' || right(base, 15)
                ELSE base END AS nome
    FROM (
        SELECT imovel_id, tipo, posicao,
               regexp_replace(regexp_replace(split_part(url, '?', 1), '^.*/', ''), '[^A-Za-z0-9._-]', '_', 'g') AS base
        FROM {TABELA} WHERE url IS NOT NULL
    ) b
) n
WHERE f.imovel_id = n.imovel_id AND f.tipo = n.tipo AND f.posicao = n.posicao;
"""

RESUMO_SQL = f"""
SELECT (SELECT array_agg(id ORDER BY id) FROM imoveis WHERE fotos IS NULL),
       (SELECT count(DISTINCT imovel_id) FROM {TABELA}),
       count(*) FILTER (WHERE tipo = 'capa'),
       count(*) FILTER (WHERE tipo = 'galeria'),
       count(*) FILTER (WHERE tipo = 'story')
FROM {TABELA};
"""


def baixar(conn, session, forcar):
    pendentes = [r[0] for r in conn.execute(PENDENTES_SQL, {"forcar": forcar})]
    if not pendentes:
        print("Fotos: tudo em dia.")
        return
    minutos = len(pendentes) / 0.5 / 60  # 1 requisição por imóvel, ~0,5 req/s
    print(f"Fotos: {len(pendentes)} imóveis a buscar (cerca de {minutos:.0f} min).")

    ok = nao_encontrados = 0
    for n, imovel_id in enumerate(pendentes, 1):
        _, fotos = requisitar(session, f"/imoveis/{imovel_id}/fotos")
        if fotos is None:
            nao_encontrados += 1
            print(f"  [{n}/{len(pendentes)}] imóvel {imovel_id}: não encontrado na API, pulando")
            continue
        conn.execute(SALVAR_SQL, (Jsonb(desembrulhar(fotos)), imovel_id))
        conn.commit()
        ok += 1
        if n % 25 == 0 or n == len(pendentes):
            print(f"  [{n}/{len(pendentes)}] fotos gravadas")

    print(f"Fotos: {ok} imóveis atualizados" + (f", {nao_encontrados} não encontrados" if nao_encontrados else "") + ".")


def main():
    parser = argparse.ArgumentParser(description="Importa as URLs das fotos dos imóveis da API Top3.")
    grupo = parser.add_mutually_exclusive_group()
    grupo.add_argument("--forcar", action="store_true", help="busca de novo as fotos de todos os imóveis")
    grupo.add_argument("--sem-baixar", action="store_true", help="não chama a API; só remonta a tabela")
    args = parser.parse_args()

    session, db_url = ler_config()

    with psycopg.connect(db_url) as conn:
        conn.execute(PREPARAR_SQL)
        conn.commit()

        if not args.sem_baixar:
            baixar(conn, session, args.forcar)

        conn.execute(CREATE_TABLE_SQL)
        with conn.cursor() as cur:
            cur.execute(MONTAR_SQL)
        sem_fotos, com_linhas, capas, galeria, stories = conn.execute(RESUMO_SQL).fetchone()
        conn.commit()

    print(f"Tabela '{TABELA}': {capas + galeria + stories} fotos de {com_linhas} imóveis "
          f"({capas} capas, {galeria} da galeria, {stories} stories).")
    if sem_fotos:
        print(f"  {len(sem_fotos)} imóveis sem fotos baixadas (serão tentados de novo na próxima execução): "
              + ", ".join(map(str, sem_fotos)))


if __name__ == "__main__":
    main()
