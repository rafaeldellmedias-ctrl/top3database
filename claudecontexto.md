# Contexto do projeto — apipostgrees

Resumo das conversas com o Claude (03/12 e 04/12/2026) para retomar o trabalho depois.

## Objetivo

Importar os imóveis da API da Top3 Agenciamentos (WordPress) para um banco PostgreSQL e
organizar os dados em tabelas com colunas tipadas: **todos os campos** de cada imóvel em
`imoveis_detalhados` e as **URLs das fotos** em `imoveis_fotos`.

## Decisões e preferências do usuário

- **Nunca abrir nem mostrar o `.env`.** Os scripts carregam o arquivo sozinhos; nos testes, usar
  scripts que leem o `.env` sem imprimir o conteúdo.
- Preencher **todos** os campos que a API oferece (pedido em 04/12).
- Fotos num **script separado** (`importar_fotos.py`), não no importador principal (04/12).
- Guardar **só as URLs** das fotos, não os arquivos das imagens (as URLs são públicas).
- Imóveis que saem do site **são apagados** do banco (04/12).
- O usuário se comunica em português; respostas e mensagens dos scripts em português.

## Arquivos do projeto

| Arquivo | Função |
|---|---|
| `importar_imoveis.py` | Baixa listagem e detalhe da API e grava o JSON bruto na tabela `imoveis` |
| `importar_fotos.py` | Baixa as URLs das fotos (`/imoveis/{id}/fotos`) e monta `imoveis_fotos` (uma linha por foto) |
| `gerar_tabela_imoveis.py` | Monta `imoveis_detalhados` (uma coluna por campo) |
| `requirements.txt` | `requests`, `psycopg[binary]`, `python-dotenv`, `truststore` |
| `.env` | `TOP3_API_KEY` e `DATABASE_URL` (não versionado; aceita URL `jdbc:postgresql://...`) |

Fluxo normal:

```
python importar_imoveis.py      # listagem + remoção dos que saíram + detalhe do que mudou (~1 min)
python importar_fotos.py        # fotos do que mudou
python gerar_tabela_imoveis.py  # segundos
```

## A API (descoberto na prática)

Base: `https://top3agenciamentos.com.br/wp-json/top3/v1` — autenticação pelo header `X-Top3-Api-Key`.

- **Resposta com BOM** no início do JSON → decodificar com `utf-8-sig`.
- **Listagem** `/imoveis?page=&per_page=&orderby=date&order=DESC`
  - Formato: `{"data": [...], "meta": {page, per_page, total, total_pages, has_next, has_previous}}`
  - Cabeçalhos `X-WP-Total` e `X-WP-TotalPages`.
  - `per_page` máximo = **50** (valores maiores são ignorados) → ~1190 imóveis = **24 páginas**.
  - Página além da última devolve `data` vazio (HTTP 200).
  - A listagem **omite os campos vazios** (o detalhe manda `""` no lugar).
- **`/imoveis/ids`** → `{"data": [todos os ids], "total": n}` numa requisição só. Mais confiável
  que a listagem paginada para saber quem existe. Em 04/12 chegou a ter 1 id a mais que a
  listagem (imóvel 46938 editado minutos antes); na execução seguinte as duas batiam.
- **404** vem como `{"code": "top3_api_not_found", "message": "Imóvel não encontrado.", ...}`.
- **Rate limit:** 5 requisições por janela de ~10 s. Cabeçalhos `X-RateLimit-Limit`,
  `X-RateLimit-Remaining`, `X-RateLimit-Reset` (epoch). ≈ 0,5 requisição/s na prática.
- **Outras rotas** (de `/top3/v1`): `/imoveis/ids`, `/imoveis/{id}`, `/imoveis/{id}/fotos`,
  `/feed/vivareal`, `/openapi.json`, `/token`, webhooks (abacate, stripe).
- `/feed/vivareal` (XML VRSync) traz só 5 imóveis — não serve para importação completa.

### Listagem x detalhe

A **listagem é só um resumo** (~20 campos): `id, titulo, slug, url, capa (miniatura 300x225),
data_atualizacao, agenciador{id,nome,email,foto}, campos{tipo_imovel, status_do_imovel,
valor_do_imovel, area_do_imovel, area_total, area_privativa, dormitorios, suite, banheiros,
vagas_de_garagem, endereco, unidade, cidade, bairro}`.

O **detalhe** `/imoveis/{id}` tem ~40 campos a mais, entre eles:

- `status`, `data_criacao`, `descricao_html`, capa em tamanho cheio
- `campos.descricao`, `pagamento` (HTML), `valor_situacao` ("Valor total" / "A partir de")
- `iptu`, `condominio`, `demi_suite`, `suite_master`, `cep`, `whatsapp`, `tour_virtual_url`
- `entrega`, `inicio_`, `apartamento_n°`, `incorporacao_nº`, `responsavel_pelo_imovel`
- Sim/Não em texto: `aceita_financiamento`, `aceita_permuta_na_troca`, `aceita_veiculo`,
  `tem_vista_para_o_mar`, `frente_mar`, `alto_padrao`, `lancamento`
- Booleanos: `vendido`, `destacar_imovel`, `download_imagens`
- Listas: `imovel.caracteristicas_do_imovel`, `empreendimento.caracteristicas_do_empreendimento`,
  `empreendimento.area_de_lazer`, `visistas.chaves` (sic)
- `endereco_maps`: address, lat, lng, zoom, place_id, street_name, street_number, state,
  state_short, post_code, country…
- `galeria_de_imagens`: lista de `{id, url, alt}` — **as URLs vêm vazias aqui**

Campos vazios no detalhe vêm como string `""` (ex.: `iptu: ""`), não como `null`.

`/imoveis/{id}/fotos` traz `capa` e `galeria_de_imagens` com URLs e tamanhos
(thumbnail 150, medium 300, large 800, full) + `galeria_de_stories` e `total`.
As URLs (`/wp-content/uploads/...`) são **públicas**: abrem sem a chave da API (testado: HTTP 200, JPEG).

### Tempo de importação (por causa do rate limit, ~0,5 req/s)

- Listagem: 24 requisições, < 1 min.
- Detalhe: 1 requisição por imóvel → carga completa ≈ 40 min. Fotos: idem, ≈ 40 min.
- Execuções normais só buscam o que mudou: `importar_imoveis.py` levou ~1 min em 04/12.

## `importar_imoveis.py` (estado atual)

- Etapa 1, listagem: sem argumentos percorre **todas as páginas** a partir da 1, 50 por página.
  `--page N` importa só a página N; `--from-page N` vai de N até a última.
- Etapa 2, detalhe: para os imóveis vistos na etapa 1, busca `/imoveis/{id}` dos que não têm
  detalhe ou cuja `data_atualizacao` da listagem mudou.
  Grava e faz commit imóvel a imóvel (se interromper, continua de onde parou).
  `--sem-detalhe` pula a etapa 2; `--forcar-detalhe` busca de novo todos.
  Primeira carga ≈ 40 min (1 requisição por imóvel a ~0,5 req/s); depois, só o que mudou.
- Fotos ficam em `importar_fotos.py` (decisão do usuário em 04/12).
- Etapa 3, remoção: numa execução completa (sem `--page`/`--from-page`), consulta `/imoveis/ids`
  (`{"data": [ids], "total": n}`, uma requisição só) e apaga de `imoveis` quem não está lá; o cascade
  limpa `imoveis_detalhados` e `imoveis_fotos`. Não apaga nada se a rota falhar, se `total` ≠ tamanho
  da lista ou se vierem menos da metade dos ids do banco. `--manter-removidos` desliga.
- `ler_config()`, `requisitar()` e `desembrulhar()` são reaproveitados por `importar_fotos.py`.
- Respeita o rate limit (dorme até o reset quando `Remaining` = 0 ou HTTP 429; usa `Retry-After` se vier).
- Tenta de novo até 5 vezes em erro de conexão, timeout e HTTP 5xx. 404 no detalhe = pula o imóvel.
- Para se a API repetir uma página inteira (proteção contra laço infinito).
- Tabela `imoveis(id BIGINT PK, dados JSONB, importado_em, atualizado_em, detalhe JSONB,
  fotos JSONB, detalhe_em)`. `detalhe` guarda o objeto de dentro de `{"data": ...}`.
  As colunas `fotos`, `fotos_em` e `fotos_atualizacao` são de `importar_fotos.py`.
- SSL resolvido com `truststore.inject_into_ssl()` no topo do script.

## `importar_fotos.py` (estado atual)

- Busca `/imoveis/{id}/fotos` (só as URLs; as imagens não são baixadas) dos imóveis sem fotos ou cuja
  `data_atualizacao` mudou desde a busca (`imoveis.fotos_atualizacao`). Commit por imóvel.
  `--forcar` busca todos; `--sem-baixar` só remonta a tabela.
- Formato: `{id, capa, galeria_de_imagens[], galeria_de_stories[], total}`; cada foto
  `{id, url, alt, sizes{thumbnail, medium, large, full}{url, w, h}}`. `total` = capa + galeria + stories.
- `imoveis_fotos(imovel_id, tipo [capa|galeria|story], posicao, foto_id, alt, url, url_thumbnail,
  url_medium, url_large, largura, altura)`, PK (imovel_id, tipo, posicao), FK com cascade.
  Remontada inteira a cada execução, na mesma transação.
- Não verificado: se trocar as fotos no site altera a `data_atualizacao`. Se não alterar, usar `--forcar`
  de vez em quando (~40 min).

## `gerar_tabela_imoveis.py` (estado atual)

- Fonte: `COALESCE(detalhe, dados)` — o detalhe quando já foi baixado, senão o resumo da listagem.
  Conferido: o detalhe contém todos os valores da listagem (a listagem só omite campos vazios);
  a única diferença é `capa`, que no detalhe vem em tamanho cheio.
- `imoveis_detalhados`: ~70 colunas definidas no dicionário `COLUNAS` (coluna → tipo, expressão).
  Sim/Não e true/false → BOOLEAN; listas → TEXT[] (vazia = NULL); números aceitam number ou
  string numérica; texto vazio → NULL; `cep` cai para `endereco_maps.post_code` se vazio;
  `descricao` = `campos.descricao` (ou `descricao_html`). Colunas extras: `tem_detalhe`, `detalhe_em`.
- Tabela já existente ganha as colunas novas via `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`.
- No fim, **avisa se a API mandou algum campo sem coluna** (compara todos os caminhos do JSON com
  os usados em `COLUNAS`).
- Índices: (cidade, bairro), tipo_imovel, valor_do_imovel, agenciador_id.
- Idempotente: insere, atualiza e remove os que saíram de `imoveis`.

## Estado do banco (verificado em 04/12/2026)

- API: 1191 imóveis. `imoveis` e `imoveis_detalhados`: 1191 linhas, todas com detalhe completo e
  nenhum campo da API sem coluna. Removidos do banco por terem saído do site: 35276 e 68176.
- Conferido: o detalhe tem todos os valores da listagem (só diferença: área 161.222 x 161.22 no
  imóvel 44427, igual após NUMERIC(10,2)).
- Valores de R$ 59 mil a R$ 40 milhões; 648 com IPTU, 770 com condomínio; 11 vendidos.
- Casos especiais já tratados: `download_imagens` às vezes é o link de um PDF (→ `download_imagens_url`);
  `endereco_maps.city` só em 6 imóveis (→ `mapa_cidade`, às vezes traz o bairro).
- `imoveis_fotos`: 30679 fotos de 1190 imóveis (1189 capas, 29464 da galeria, 26 stories). Bate com o
  `total` da API e com a galeria do detalhe em todos.
- **Bug da API:** imóvel 65600 (PADANG PADANG) está publicado e o detalhe lista capa + 16 fotos, mas
  `/imoveis/65600/fotos` responde 404 "Imóvel não encontrado". `importar_fotos.py` tenta de novo a cada
  execução. Avisar quem mantém o site.

## Problemas conhecidos

- Saída do script redirecionada para arquivo no Windows usa cp1252: evitar caracteres fora do
  Latin-1 nos `print` (ou rodar com `PYTHONIOENCODING=utf-8`). Já quebrou uma vez com "≈".
- `load_dotenv()` sem caminho falhava ao rodar via stdin; os scripts usam
  `load_dotenv(Path(__file__).with_name(".env"))`.
- Python do sistema: 3.14 em `C:/Users/rafae/AppData/Local/Programs/Python/Python314`
  (sem venv; dependências instaladas direto, incluindo `truststore`).
- Dados estranhos vindos da própria API (ex.: casa com `status_do_imovel` = "Terreno").

## Histórico

- **03/12:** primeira versão — importação só da listagem para `imoveis.dados` e tabela
  `imoveis_detalhados` com ~24 colunas.
- **04/12:**
  - Instalado `truststore` (correção do SSL).
  - Importador passou a buscar o detalhe de cada imóvel. Começou buscando também as fotos; o
    usuário pediu para separar, e as fotos foram para `importar_fotos.py`.
  - `imoveis_detalhados` foi apagada e recriada uma vez (é derivada; nada dependia dela) para as
    colunas novas ficarem em ordem lógica; hoje tem 73 colunas.
  - Adicionada a remoção de imóveis que saíram do site (via `/imoveis/ids`).
  - Primeiro commit no git: `e1aa119` na branch `master` (o repositório não tinha commits; sem
    remoto configurado, nada foi enviado). `.env` e `__pycache__/` estão no `.gitignore`.

## O que falta (levantado em 04/12/2026)

O objetivo principal está cumprido: todos os imóveis, com todos os campos e as URLs das fotos,
estão no banco e conferidos. O que sobra:

### Pendências pequenas

1. **Fotos do imóvel 65600** — depende de quem mantém o site corrigir o 404 em
   `/imoveis/65600/fotos`. Quando corrigirem, `importar_fotos.py` pega sozinho (tenta a cada execução).

### Próximos passos recomendados

2. **Agendar a atualização** — hoje o banco só fica em dia quando alguém roda os três scripts à mão.
   Proposta: um `atualizar.bat` que roda `importar_imoveis.py`, `importar_fotos.py` e
   `gerar_tabela_imoveis.py` em sequência, registrado no Agendador de Tarefas do Windows
   (ex.: uma vez por dia). Só roda com o computador ligado.
3. **Testar se as fotos se atualizam sozinhas** — não está confirmado que trocar as fotos de um
   imóvel no site muda a `data_atualizacao`. Se não mudar, fotos novas não são baixadas
   automaticamente (alternativa: `importar_fotos.py --forcar` de vez em quando, ~40 min).
   Para testar: editar as fotos de um imóvel no painel do site e rodar o script.

### Depende do uso dos dados (perguntado ao usuário em 04/12, sem resposta ainda)

4. **GitHub** — configurar um remoto e enviar o código, se outra pessoa ou sistema for usar.
5. **Consultas/views prontas** — se os dados forem alimentar um site, planilha ou painel
   (ex.: imóveis disponíveis por cidade, faixa de preço, vista para o mar).
6. Baixar os arquivos das imagens (hoje só as URLs), se um dia for preciso.
7. Tabela `agenciadores` separada, ligada por `agenciador_id`.
