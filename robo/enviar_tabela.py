"""Envia a tabela de produtos (produtos.csv) para outro repositório, definido só nos segredos.

- O repositório de destino (TABELA_REPO) e a chave (TABELA_TOKEN) ficam nos segredos do GitHub:
  nada disso aparece no código nem nos registros.
- A chave deve ser "fine-grained", só com acesso ao repositório de destino e só à permissão Contents.
- Envia um único arquivo, produtos.csv, com Categoria, Produto e Link. Só links de produto do Mercado Livre.
- Cada envio troca só a tabela (os outros arquivos ficam) num único commit: não acumula histórico.
- Não envia se a tabela não mudou, se veio vazia ou se encolheu demais de repente.
Só usa a biblioteca padrão do Python.
"""
from __future__ import annotations

import base64
import csv
import io
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
ARQ_LISTA = RAIZ / "dados" / "lista_produtos.json"
API = "https://api.github.com"
ARQUIVO = "produtos.csv"
MENSAGEM = "Tabela de produtos"
AUTOR = {"name": "Tabela", "email": "tabela@users.noreply.github.com"}
REPO_OK = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
LINK_OK = re.compile(r"https://(www\.|produto\.)?mercadolivre\.com\.br/[A-Za-z0-9/_-]{3,300}")
MINIMO = 100
QUEDA_MAXIMA = 0.5


def _seguro(texto: str) -> str:
    """Planilhas não tratam o texto como fórmula (=, +, -, @)."""
    texto = " ".join(str(texto).split())
    return "'" + texto if texto[:1] in ("=", "+", "-", "@") else texto


def tabela(lista: dict) -> tuple[str, int]:
    saida = io.StringIO()
    w = csv.writer(saida, lineterminator="\n")
    w.writerow(["Categoria", "Produto", "Link"])
    vistos = set()
    for g in lista.get("grupos") or []:
        for i in (g.get("itens") or []) if isinstance(g, dict) else []:
            link = i.get("link") if isinstance(i, dict) else None
            if isinstance(link, str) and LINK_OK.fullmatch(link) and link not in vistos and i.get("nome"):
                vistos.add(link)
                w.writerow([_seguro(g.get("nome") or ""), _seguro(i["nome"])[:200], link])
    return saida.getvalue(), len(vistos)


class GitHub:
    def __init__(self, token: str, repo: str):
        self.token, self.repo = token, repo

    def chamar(self, metodo: str, caminho: str, dados: dict | None = None):
        req = urllib.request.Request(f"{API}/repos/{self.repo}{caminho}", method=metodo,
                                     data=json.dumps(dados).encode() if dados is not None else None,
                                     headers={"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
                                              "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "tabela"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode() or "null")
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"GitHub respondeu {e.code} em {metodo} {caminho.split('?')[0]}") from None

    def atual(self) -> tuple[str | None, str | None, str | None]:
        """(commit da branch principal, árvore, conteúdo atual da tabela). Repositório vazio: tudo None."""
        try:
            info = self.chamar("GET", "")
            branch = info["default_branch"]
            ref = self.chamar("GET", f"/git/ref/heads/{branch}")
        except RuntimeError:
            return None, None, None
        commit = self.chamar("GET", f"/git/commits/{ref['object']['sha']}")
        arvore = self.chamar("GET", f"/git/trees/{commit['tree']['sha']}")
        blob = next((x for x in arvore.get("tree", []) if x.get("path") == ARQUIVO), None)
        conteudo = None
        if blob:
            b = self.chamar("GET", f"/git/blobs/{blob['sha']}")
            conteudo = base64.b64decode(b["content"]).decode("utf-8")
        return ref["object"]["sha"], commit["tree"]["sha"], conteudo

    def enviar(self, conteudo: str, pai: str | None, arvore_base: str | None) -> bool:
        """Troca só a tabela e mantém os outros arquivos do repositório (ex.: uma planilha guardada lá).
        Devolve False se o repositório mudou no meio do envio: aí não sobrescreve nada e tenta na próxima rodada."""
        blob = self.chamar("POST", "/git/blobs", {"content": base64.b64encode(conteudo.encode()).decode(), "encoding": "base64"})
        nova = {"tree": [{"path": ARQUIVO, "mode": "100644", "type": "blob", "sha": blob["sha"]}]}
        if arvore_base:
            nova["base_tree"] = arvore_base
        arvore = self.chamar("POST", "/git/trees", nova)
        # commit sem "pai": a versão nova substitui a antiga, e o repositório fica sempre com um único commit (sem histórico)
        commit = self.chamar("POST", "/git/commits", {"message": MENSAGEM, "tree": arvore["sha"], "parents": [],
                                                      "author": AUTOR, "committer": AUTOR})
        branch = self.chamar("GET", "").get("default_branch") or "main"
        if not pai:
            self.chamar("POST", "/git/refs", {"ref": f"refs/heads/{branch}", "sha": commit["sha"]})
            return True
        if self.chamar("GET", f"/git/ref/heads/{branch}")["object"]["sha"] != pai:
            return False  # alguém salvou algo (ex.: a planilha) enquanto a tabela era montada: não apaga o que chegou
        self.chamar("PATCH", f"/git/refs/heads/{branch}", {"sha": commit["sha"], "force": True})
        return True

def main() -> int:
    token, repo = os.environ.get("TABELA_TOKEN", ""), os.environ.get("TABELA_REPO", "").strip()
    if not token or not repo:
        print("Sem os segredos da tabela: nada a enviar.")
        return 0
    if not REPO_OK.fullmatch(repo):
        print("TABELA_REPO deve ter o formato dono/repositorio.")
        return 1
    try:
        lista = json.loads(ARQ_LISTA.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        print("Lista de produtos indisponível: nada a enviar.")
        return 0
    conteudo, n = tabela(lista)
    if n < MINIMO:
        print(f"Tabela com só {n} produtos: parece erro, nada enviado.")
        return 1
    gh = GitHub(token, repo)
    pai, arvore_base, atual = gh.atual()
    if atual == conteudo:
        print("A tabela não mudou.")
        return 0
    anterior = max(0, (atual or "").count("\n") - 1)
    if anterior and n < anterior * QUEDA_MAXIMA:
        print(f"A tabela cairia de {anterior} para {n} produtos: parece erro, nada enviado.")
        return 1
    if not gh.enviar(conteudo, pai, arvore_base):
        print("O repositório mudou durante o envio: nada sobrescrito, tenta na próxima rodada.")
        return 0
    print(f"Tabela enviada: {n} produtos.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RuntimeError as e:  # mensagem sem a chave nem o nome do repositório
        print(f"Falha ao enviar a tabela: {e}")
        sys.exit(1)
