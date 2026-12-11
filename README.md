# Imóveis Top3 → PostgreSQL

Scripts que copiam os imóveis do site da Top3 Agenciamentos (pela API dele) para um banco
PostgreSQL, com todos os campos de cada imóvel, as fotos e os arquivos das imagens.

## O que cada script faz

| Script | O que faz | Tempo |
|---|---|---|
| `importar_imoveis.py` | Atualização do dia a dia: traz imóveis novos e alterados e apaga os que saíram do site | ~1 min |
| `carga_completa_imoveis.py` | Apaga os dados da tabela `imoveis` (a tabela fica) e importa tudo de novo, do zero | ~40 min |
| `importar_fotos.py` | Busca os links das fotos de cada imóvel | ~1 min (40 min na 1ª vez) |
| `baixar_fotos.py` | Baixa os arquivos das fotos para a pasta `fotos/` | só o que falta |
| `gerar_tabela_imoveis.py` | Monta a tabela final, com uma coluna para cada campo | segundos |

### `importar_imoveis.py`: atualização normal

Lê a lista de imóveis da API e grava na tabela `imoveis`. Só busca a ficha completa
(o detalhe) dos imóveis novos ou que mudaram desde a última vez. Os imóveis que saíram
do site são apagados do banco.

```
python importar_imoveis.py                     # o normal
python importar_imoveis.py --sem-detalhe       # só a lista, sem as fichas completas
python importar_imoveis.py --forcar-detalhe    # busca de novo a ficha de todos
python importar_imoveis.py --manter-removidos  # não apaga os que saíram do site
python importar_imoveis.py --page 5            # só a página 5 da lista
```

Se for interrompido, é só rodar de novo: ele continua de onde parou.

### `carga_completa_imoveis.py`: carga do zero

Faz o mesmo que o anterior, mas sem olhar o que já está no banco. Baixa a lista e a ficha
completa de **todos** os imóveis. Depois apaga os dados da tabela `imoveis` e grava tudo de novo. A tabela em si não é apagada:
continua com as mesmas colunas, só as linhas são trocadas.

```
python carga_completa_imoveis.py                # lista + ficha de todos (cerca de 40 min)
python carga_completa_imoveis.py --sem-detalhe  # só a lista (menos de 1 min)
```

- Se der erro ou for interrompido no meio, o banco fica como estava (só grava no final).
- Não continua de onde parou: rodar de novo começa do zero.
- **Apaga também os dados de `imoveis_detalhados` e `imoveis_fotos`** (as tabelas ficam, vazias). Depois dele, rode
  `importar_fotos.py` (que vai buscar as fotos de todos, cerca de 40 min), `baixar_fotos.py`
  e `gerar_tabela_imoveis.py`.

Use quando quiser garantir que o banco é uma cópia exata do site. No dia a dia, use
`importar_imoveis.py`.

### `importar_fotos.py`: links das fotos

Para cada imóvel, busca os links da capa, da galeria e dos stories e monta a tabela
`imoveis_fotos` (uma linha por foto). Só busca de novo as fotos dos imóveis que mudaram.

```
python importar_fotos.py               # o normal
python importar_fotos.py --forcar      # busca de novo as fotos de todos
python importar_fotos.py --sem-baixar  # não chama a API, só remonta a tabela
```

### `baixar_fotos.py`: arquivos das fotos

Baixa as imagens (tamanho original) para `fotos/<id do imóvel>/`. Pula as que já estão na
pasta, então pode ser interrompido e rodado de novo. A carga completa tem cerca de 30 mil
fotos e 10 GB.

```
python baixar_fotos.py           # baixa o que falta
python baixar_fotos.py --limpar  # também apaga da pasta as fotos que saíram do site
```

### `gerar_tabela_imoveis.py`: tabela final

Transforma os dados brutos da tabela `imoveis` na tabela `imoveis_detalhados`: uma linha por
imóvel e uma coluna para cada campo (valor, área, quartos, cidade, bairro, IPTU etc.), com os
tipos certos (números, sim/não, listas). No fim, avisa se a API mandou algum campo novo que
ainda não tem coluna.

```
python gerar_tabela_imoveis.py
```

## Ordem para rodar

Atualização normal:

```
python importar_imoveis.py
python importar_fotos.py
python baixar_fotos.py
python gerar_tabela_imoveis.py
```

Carga do zero: troque a primeira linha por `python carga_completa_imoveis.py`.

## Tabelas no banco

| Tabela | Conteúdo | Quem preenche |
|---|---|---|
| `imoveis` | Dados brutos da API (JSON), um imóvel por linha | `importar_imoveis.py` / `carga_completa_imoveis.py` |
| `imoveis_fotos` | Uma linha por foto, com os links e o caminho do arquivo na pasta | `importar_fotos.py` |
| `imoveis_detalhados` | Tabela final, uma coluna por campo; **é a que se usa para consultas** | `gerar_tabela_imoveis.py` |

`imoveis_fotos` e `imoveis_detalhados` dependem de `imoveis`: quando um imóvel é apagado de
lá, as linhas dele nas outras duas também são apagadas.

## Configuração

1. Instale as dependências: `pip install -r requirements.txt`
2. Crie um arquivo `.env` na pasta dos scripts com:

```
TOP3_API_KEY=<chave da API da Top3>
DATABASE_URL=postgresql://usuario:senha@localhost:5432/imoveis
```

O `.env` tem senhas e não vai para o git.

## Bom saber

- A API aceita poucas requisições por vez (~1 a cada 2 segundos). Por isso buscar a ficha ou
  as fotos de todos os imóveis demora cerca de 40 min. Os scripts esperam sozinhos quando o
  limite é atingido.
- Os arquivos das fotos vêm de outro servidor, sem esse limite, por isso o download é rápido.
- O imóvel 65600 tem um erro na API: as fotos dele respondem "não encontrado". As fotos dele
  vão aparecer quando o site for corrigido.
