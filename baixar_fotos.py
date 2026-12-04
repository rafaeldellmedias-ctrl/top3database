"""
Baixa os arquivos das fotos dos imóveis (tamanho original) para a pasta 'fotos',
dentro da pasta dos scripts:

    fotos/<id do imóvel>/<id da foto>-<nome do arquivo no site>

A lista de fotos e o caminho de cada arquivo vêm da tabela 'imoveis_fotos'
(coluna 'arquivo'), montada por importar_fotos.py.

Uso:
    python baixar_fotos.py           # baixa as fotos que ainda não estão na pasta
    python baixar_fotos.py --limpar  # também apaga da pasta as fotos que saíram do site

Pode ser interrompido e rodado de novo: arquivos já baixados são pulados, e cada foto
é gravada primeiro num arquivo temporário, então nunca fica um arquivo pela metade.

Configuração (variável de ambiente ou arquivo .env):
    DATABASE_URL   ex.: postgresql://usuario:senha@localhost:5432/imoveis
"""

import argparse
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import truststore

truststore.inject_into_ssl()

import psycopg  # noqa: E402
import requests  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

PASTA_SCRIPTS = Path(__file__).resolve().parent
PASTA_FOTOS = PASTA_SCRIPTS / "fotos"
DOWNLOADS_SIMULTANEOS = 4  # gentil com o servidor do site
MAX_TENTATIVAS = 3

FOTOS_SQL = """
SELECT DISTINCT ON (arquivo) arquivo, url
FROM imoveis_fotos
WHERE arquivo IS NOT NULL AND url IS NOT NULL
ORDER BY arquivo;
"""


def baixar(session, url, destino):
    """Baixa url em destino. Retorna o tamanho em bytes; levanta exceção se não conseguir."""
    temporario = destino.with_name(destino.name + ".parcial")
    for tentativa in range(1, MAX_TENTATIVAS + 1):
        try:
            with session.get(url, timeout=60, stream=True) as resp:
                if resp.status_code == 404:
                    raise FileNotFoundError(f"404 em {url}")
                resp.raise_for_status()
                with open(temporario, "wb") as f:
                    for bloco in resp.iter_content(64 * 1024):
                        f.write(bloco)
            tamanho = temporario.stat().st_size
            if tamanho == 0:
                raise IOError(f"arquivo vazio em {url}")
            os.replace(temporario, destino)
            return tamanho
        except FileNotFoundError:
            temporario.unlink(missing_ok=True)
            raise
        except (requests.RequestException, IOError):
            temporario.unlink(missing_ok=True)
            if tentativa == MAX_TENTATIVAS:
                raise
            time.sleep(2 * tentativa)


def limpar(esperados):
    """Apaga da pasta fotos/ os arquivos que não estão mais na tabela, e as pastas vazias."""
    apagados = 0
    for arquivo in PASTA_FOTOS.rglob("*"):
        if arquivo.is_file() and arquivo.resolve() not in esperados:
            arquivo.unlink()
            apagados += 1
    for pasta in sorted((p for p in PASTA_FOTOS.iterdir() if p.is_dir()), reverse=True):
        if not any(pasta.iterdir()):
            pasta.rmdir()
    print(f"Limpeza: {apagados} arquivos que não estão mais no site foram apagados.")


def main():
    parser = argparse.ArgumentParser(description="Baixa os arquivos das fotos dos imóveis para a pasta 'fotos'.")
    parser.add_argument("--limpar", action="store_true", help="apaga da pasta as fotos que não estão mais no site")
    args = parser.parse_args()

    load_dotenv(PASTA_SCRIPTS / ".env")
    db_url = os.getenv("DATABASE_URL")
    if not db_url:
        sys.exit("Defina DATABASE_URL (no ambiente ou no arquivo .env).")

    with psycopg.connect(db_url.removeprefix("jdbc:")) as conn:
        fotos = conn.execute(FOTOS_SQL).fetchall()
    if not fotos:
        sys.exit("A tabela imoveis_fotos está vazia; rode importar_fotos.py antes.")

    destinos = [(PASTA_SCRIPTS / arquivo, url) for arquivo, url in fotos]
    pendentes = [(d, u) for d, u in destinos if not d.exists()]
    print(f"Fotos: {len(destinos)} no total, {len(destinos) - len(pendentes)} já na pasta, {len(pendentes)} a baixar.")
    print(f"Pasta: {PASTA_FOTOS}")

    baixadas = falhas = 0
    total_bytes = 0
    inicio = time.time()
    session = requests.Session()
    session.mount("https://", requests.adapters.HTTPAdapter(pool_maxsize=DOWNLOADS_SIMULTANEOS))
    for destino, _ in pendentes:
        destino.parent.mkdir(parents=True, exist_ok=True)

    pool = ThreadPoolExecutor(DOWNLOADS_SIMULTANEOS)
    try:
        tarefas = {pool.submit(baixar, session, url, destino): (destino, url) for destino, url in pendentes}
        for n, tarefa in enumerate(as_completed(tarefas), 1):
            destino, url = tarefas[tarefa]
            try:
                total_bytes += tarefa.result()
                baixadas += 1
            except Exception as e:  # uma foto com problema não para as outras
                falhas += 1
                print(f"  falhou: {destino.relative_to(PASTA_SCRIPTS)} ({e.__class__.__name__}: {e})")
            if n % 500 == 0 or n == len(pendentes):
                minutos = (time.time() - inicio) / 60
                print(f"  [{n}/{len(pendentes)}] {total_bytes / 1024**3:.2f} GB baixados em {minutos:.0f} min")
    except KeyboardInterrupt:
        # cancela a fila; só terminam as fotos que já estavam baixando
        pool.shutdown(wait=True, cancel_futures=True)
        sys.exit("Interrompido. Rode de novo para continuar de onde parou.")
    pool.shutdown()

    print(f"Concluído: {baixadas} fotos baixadas ({total_bytes / 1024**3:.2f} GB)"
          + (f", {falhas} falharam (serão tentadas de novo na próxima execução)" if falhas else "") + ".")

    if args.limpar:
        limpar({d.resolve() for d, _ in destinos})


if __name__ == "__main__":
    main()
