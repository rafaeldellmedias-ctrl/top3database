"""
Lê o JSON bruto da tabela 'imoveis' (gerada por importar_imoveis.py) e monta a
tabela 'imoveis_detalhados', com uma linha por imóvel e uma coluna tipada para cada
informação. As fotos ficam para um script separado.

Uso:
    python gerar_tabela_imoveis.py

Pode ser rodado quantas vezes quiser: insere imóveis novos, atualiza os existentes
e remove os que não estão mais na tabela 'imoveis'.

Usa o detalhe do imóvel (imoveis.detalhe) quando já foi baixado; senão, o resumo da
listagem (imoveis.dados), e as colunas que só existem no detalhe ficam NULL.
No fim avisa se a API mandou algum campo que ainda não tem coluna aqui.

Configuração (variável de ambiente ou arquivo .env):
    DATABASE_URL   ex.: postgresql://usuario:senha@localhost:5432/imoveis
"""

import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv

TABELA = "imoveis_detalhados"

# Caminhos do JSON que viraram coluna (preenchido pelas funções abaixo).
CAMINHOS_USADOS = set()
# A galeria (no detalhe as URLs vêm vazias) fica para o script de fotos.
CAMINHOS_USADOS.add("campos,galeria_de_imagens")


def _json(caminho):
    CAMINHOS_USADOS.add(caminho)
    return f"dados #> '{{{caminho}}}'"


def _txt(caminho):
    CAMINHOS_USADOS.add(caminho)
    return f"btrim(dados #>> '{{{caminho}}}')"


def texto(caminho):
    """Texto do JSON; string vazia vira NULL."""
    return f"NULLIF({_txt(caminho)}, '')"


def numero(caminho, tipo="NUMERIC"):
    """Número do JSON, ou string só com dígitos ("2000", "12.5"); qualquer outra coisa vira NULL."""
    v, t = _json(caminho), _txt(caminho)
    return (
        f"CASE WHEN jsonb_typeof({v}) = 'number' THEN ({v})::text::numeric::{tipo} "
        f"WHEN jsonb_typeof({v}) = 'string' AND {t} ~ '^-?[0-9]+([.][0-9]+)?$' THEN ({t})::numeric::{tipo} END"
    )


def booleano(caminho):
    """true/false do JSON ou texto "Sim"/"Não"."""
    v, t = _json(caminho), _txt(caminho)
    return (
        f"CASE WHEN jsonb_typeof({v}) = 'boolean' THEN ({v})::boolean "
        f"WHEN lower({t}) IN ('sim', 's', 'true', '1') THEN true "
        f"WHEN lower({t}) IN ('não', 'nao', 'n', 'false', '0') THEN false END"
    )


def lista(caminho):
    """Lista do JSON como TEXT[]; lista vazia vira NULL."""
    v = _json(caminho)
    return (
        f"CASE WHEN jsonb_typeof({v}) = 'array' AND jsonb_array_length({v}) > 0 "
        f"THEN ARRAY(SELECT jsonb_array_elements_text({v})) END"
    )


def data_hora(caminho):
    t = _txt(caminho)
    return (
        f"CASE WHEN {t} ~ '^\\d{{4}}-\\d{{2}}-\\d{{2}}( \\d{{2}}:\\d{{2}}(:\\d{{2}})?)?$' "
        f"AND {t} NOT LIKE '0000%' THEN ({t})::timestamp END"
    )


def link(caminho):
    """Texto só se for uma URL (http/https); senão NULL."""
    t = _txt(caminho)
    return f"CASE WHEN {t} ~* '^https?://' THEN {t} END"


def primeiro(*expressoes):
    return f"COALESCE({', '.join(expressoes)})"


MAPA = "campos,endereco_maps"

# coluna -> (tipo, expressão SQL que extrai o valor do JSON do imóvel)
COLUNAS = {
    # identificação
    "titulo":                   ("TEXT", texto("titulo")),
    "slug":                     ("TEXT", texto("slug")),
    "url":                      ("TEXT", texto("url")),
    "status":                   ("TEXT", texto("status")),
    "tipo_imovel":              ("TEXT", texto("campos,tipo_imovel")),
    "status_do_imovel":         ("TEXT", texto("campos,status_do_imovel")),
    # valores
    "valor_situacao":           ("TEXT", texto("campos,valor_situacao")),
    "valor_do_imovel":          ("NUMERIC(14, 2)", numero("campos,valor_do_imovel")),
    "iptu":                     ("NUMERIC(14, 2)", numero("campos,iptu")),
    "condominio":               ("NUMERIC(14, 2)", numero("campos,condominio")),
    "pagamento":                ("TEXT", texto("campos,pagamento")),
    "aceita_financiamento":     ("BOOLEAN", booleano("campos,aceita_financiamento")),
    "aceita_permuta":           ("BOOLEAN", booleano("campos,aceita_permuta_na_troca")),
    "aceita_veiculo":           ("BOOLEAN", booleano("campos,aceita_veiculo")),
    # cômodos e áreas
    "dormitorios":              ("INTEGER", numero("campos,dormitorios", "INTEGER")),
    "suites":                   ("INTEGER", numero("campos,suite", "INTEGER")),
    "demi_suites":              ("INTEGER", numero("campos,demi_suite", "INTEGER")),
    "suites_master":            ("INTEGER", numero("campos,suite_master", "INTEGER")),
    "banheiros":                ("INTEGER", numero("campos,banheiros", "INTEGER")),
    "vagas_de_garagem":         ("INTEGER", numero("campos,vagas_de_garagem", "INTEGER")),
    "area_do_imovel":           ("NUMERIC(10, 2)", numero("campos,area_do_imovel")),
    "area_privativa":           ("NUMERIC(10, 2)", numero("campos,area_privativa")),
    "area_total":               ("NUMERIC(10, 2)", numero("campos,area_total")),
    # unidade e empreendimento
    "unidade":                  ("TEXT", texto("campos,unidade")),
    "apartamento_numero":       ("TEXT", texto("campos,apartamento_n°")),
    "incorporacao_numero":      ("TEXT", texto("campos,incorporacao_nº")),
    "inicio":                   ("TEXT", texto("campos,inicio_")),
    "entrega":                  ("TEXT", texto("campos,entrega")),
    "lancamento":               ("BOOLEAN", booleano("campos,lancamento")),
    "alto_padrao":              ("BOOLEAN", booleano("campos,alto_padrao")),
    "tem_vista_para_o_mar":     ("BOOLEAN", booleano("campos,tem_vista_para_o_mar")),
    "frente_mar":               ("BOOLEAN", booleano("campos,frente_mar")),
    "vendido":                  ("BOOLEAN", booleano("campos,vendido")),
    "caracteristicas_do_imovel":         ("TEXT[]", lista("campos,imovel,caracteristicas_do_imovel")),
    "caracteristicas_do_empreendimento": ("TEXT[]", lista("campos,empreendimento,caracteristicas_do_empreendimento")),
    "area_de_lazer":            ("TEXT[]", lista("campos,empreendimento,area_de_lazer")),
    "visitas_chaves":           ("TEXT[]", lista("campos,visistas,chaves")),  # "visistas" é o nome na API
    # endereço
    "endereco":                 ("TEXT", texto("campos,endereco")),
    "bairro":                   ("TEXT", texto("campos,bairro")),
    "cidade":                   ("TEXT", texto("campos,cidade")),
    "cep":                      ("TEXT", primeiro(texto("campos,cep"), texto(f"{MAPA},post_code"))),
    "logradouro":               ("TEXT", texto(f"{MAPA},street_name")),
    "logradouro_abreviado":     ("TEXT", texto(f"{MAPA},street_name_short")),
    "numero":                   ("TEXT", texto(f"{MAPA},street_number")),
    "estado":                   ("TEXT", texto(f"{MAPA},state")),
    "uf":                       ("TEXT", texto(f"{MAPA},state_short")),
    "pais":                     ("TEXT", texto(f"{MAPA},country")),
    "pais_sigla":               ("TEXT", texto(f"{MAPA},country_short")),
    "latitude":                 ("DOUBLE PRECISION", numero(f"{MAPA},lat", "DOUBLE PRECISION")),
    "longitude":                ("DOUBLE PRECISION", numero(f"{MAPA},lng", "DOUBLE PRECISION")),
    "mapa_endereco":            ("TEXT", texto(f"{MAPA},address")),
    "mapa_nome":                ("TEXT", texto(f"{MAPA},name")),
    "mapa_cidade":              ("TEXT", texto(f"{MAPA},city")),  # raro; às vezes traz o bairro
    "mapa_zoom":                ("INTEGER", numero(f"{MAPA},zoom", "INTEGER")),
    "mapa_place_id":            ("TEXT", texto(f"{MAPA},place_id")),
    # descrição e divulgação
    "descricao":                ("TEXT", primeiro(texto("campos,descricao"), texto("descricao_html"))),
    "whatsapp":                 ("TEXT", texto("campos,whatsapp")),
    "tour_virtual_url":         ("TEXT", texto("campos,tour_virtual_url")),
    "destacar_imovel":          ("BOOLEAN", booleano("campos,destacar_imovel")),
    # normalmente true/false, mas às vezes vem o link de um arquivo (ex.: PDF da planta)
    "download_imagens":         ("BOOLEAN", primeiro(booleano("campos,download_imagens"),
                                                     f"CASE WHEN {link('campos,download_imagens')} IS NOT NULL THEN true END")),
    "download_imagens_url":     ("TEXT", link("campos,download_imagens")),
    "capa":                     ("TEXT", texto("capa")),
    # agenciador
    "responsavel_pelo_imovel":  ("BIGINT", numero("campos,responsavel_pelo_imovel", "BIGINT")),
    "agenciador_id":            ("BIGINT", numero("agenciador,id", "BIGINT")),
    "agenciador_nome":          ("TEXT", texto("agenciador,nome")),
    "agenciador_email":         ("TEXT", texto("agenciador,email")),
    "agenciador_foto":          ("TEXT", texto("agenciador,foto")),
    # datas
    "data_criacao":             ("TIMESTAMP", data_hora("data_criacao")),
    "data_atualizacao":         ("TIMESTAMP", data_hora("data_atualizacao")),
}
CAMINHOS_USADOS.add("id")

# Colunas que não vêm do JSON.
EXTRAS = {
    "tem_detalhe":     ("BOOLEAN NOT NULL DEFAULT false", "tem_detalhe"),
    "detalhe_em":      ("TIMESTAMPTZ", "detalhe_em"),
}

CREATE_TABLE_SQL = (
    f"CREATE TABLE IF NOT EXISTS {TABELA} (\n"
    "    id BIGINT PRIMARY KEY REFERENCES imoveis (id) ON DELETE CASCADE,\n"
    + "".join(f"    {c} {t},\n" for c, (t, _) in {**COLUNAS, **EXTRAS}.items())
    + "    sincronizado_em TIMESTAMPTZ NOT NULL DEFAULT now()\n);\n"
    # tabela criada por uma versão anterior: acrescenta as colunas que faltam
    + "".join(f"ALTER TABLE {TABELA} ADD COLUMN IF NOT EXISTS {c} {t};\n" for c, (t, _) in {**COLUNAS, **EXTRAS}.items())
    + f"""
CREATE INDEX IF NOT EXISTS {TABELA}_cidade_bairro_idx ON {TABELA} (cidade, bairro);
CREATE INDEX IF NOT EXISTS {TABELA}_tipo_idx          ON {TABELA} (tipo_imovel);
CREATE INDEX IF NOT EXISTS {TABELA}_valor_idx         ON {TABELA} (valor_do_imovel);
CREATE INDEX IF NOT EXISTS {TABELA}_agenciador_idx    ON {TABELA} (agenciador_id);
"""
)

# Usa o detalhe quando existe; senão o resumo da listagem.
BASE_SQL = """
base AS (
    SELECT id, COALESCE(detalhe, dados) AS dados, detalhe IS NOT NULL AS tem_detalhe, detalhe_em
    FROM imoveis
)"""

TODAS = {**COLUNAS, **EXTRAS}
UPSERT_SQL = f"""
WITH {BASE_SQL}
INSERT INTO {TABELA} (id, {", ".join(TODAS)})
SELECT id, {", ".join(expr for _, expr in TODAS.values())}
FROM base
ON CONFLICT (id) DO UPDATE SET
    {", ".join(f"{c} = EXCLUDED.{c}" for c in TODAS)},
    sincronizado_em = now();
"""

# Todos os caminhos "folha" (valores que não são objeto) presentes no JSON dos imóveis.
CAMINHOS_SQL = """
WITH RECURSIVE k(caminho, valor) AS (
    SELECT ARRAY[e.key], e.value
    FROM imoveis i, jsonb_each(COALESCE(i.detalhe, i.dados)) e
  UNION ALL
    SELECT k.caminho || e.key, e.value
    FROM k, jsonb_each(k.valor) e
    WHERE jsonb_typeof(k.valor) = 'object'
)
SELECT array_to_string(caminho, ','), count(*)
FROM k
WHERE jsonb_typeof(valor) <> 'object'
GROUP BY 1
ORDER BY 1;
"""


def campos_sem_coluna(conn):
    """Caminhos do JSON que não estão em nenhuma coluna (nem são prefixo de uma)."""
    faltando = []
    for caminho, qtd in conn.execute(CAMINHOS_SQL):
        if caminho in CAMINHOS_USADOS or any(u.startswith(caminho + ",") for u in CAMINHOS_USADOS):
            continue
        faltando.append((caminho, qtd))
    return faltando


def main():
    load_dotenv(Path(__file__).with_name(".env"))
    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        sys.exit("Defina DATABASE_URL (no ambiente ou no arquivo .env).")
    db_url = db_url.removeprefix("jdbc:")

    with psycopg.connect(db_url) as conn:
        conn.execute(CREATE_TABLE_SQL)
        gravados = conn.execute(UPSERT_SQL).rowcount
        removidos = conn.execute(
            f"DELETE FROM {TABELA} d WHERE NOT EXISTS (SELECT 1 FROM imoveis i WHERE i.id = d.id)"
        ).rowcount
        com_detalhe, total = conn.execute("SELECT count(*) FILTER (WHERE tem_detalhe), count(*) FROM " + TABELA).fetchone()
        faltando = campos_sem_coluna(conn)
        conn.commit()

    print(f"Tabela '{TABELA}': {gravados} imóveis inseridos/atualizados, {removidos} removidos.")
    print(f"  {com_detalhe} de {total} com detalhe completo" + ("." if com_detalhe == total else
          " (os demais só com o resumo da listagem; rode importar_imoveis.py)."))
    if faltando:
        print("ATENÇÃO: campos da API que ainda não têm coluna em", TABELA)
        for caminho, qtd in faltando:
            print(f"  {caminho}  ({qtd} imóveis)")


if __name__ == "__main__":
    main()
