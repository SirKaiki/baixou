"""Teste do Baixou: o Mercado Livre mostra o preço para um programa simples, rodando na sua casa?

O que este programa faz (e só isso):
- baixa a lista dos mais vendidos que o próprio Baixou já publica (sirkaiki.github.io);
- escolhe 5 produtos, de categorias diferentes;
- abre a página pública de cada um, uma a cada 15 segundos, como visitante:
  sem login, sem cookies, sem link de afiliado e se identificando como programa (não finge ser navegador);
- procura o preço na página e mostra o resultado na tela;
- PARA na primeira tela de verificação, bloqueio ou erro, sem tentar contornar.

Não grava nada no computador, não usa senha nem chave e não envia nada para lugar nenhum.
Como usar: dê dois cliques neste arquivo (precisa do Python instalado) e espere uns 2 minutos.
"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.error
import urllib.request
from html import unescape
from urllib.parse import urlsplit, urlunsplit

LISTA = "https://sirkaiki.github.io/baixou/data/mais_vendidos.json"
QUANTOS = 5
PAUSA_S = 15
IDENTIDADE = "Mozilla/5.0 (compatible; BaixouPrecos/0.1; teste manual)"
HOSTS_ML = ("mercadolivre.com.br",)
SINAIS_BLOQUEIO = ("captcha", "verification", "suspicious", "login")  # no endereço final da página


def baixar(url: str) -> tuple[int, str, str]:
    """(código HTTP, endereço final, conteúdo). Sem cookies: cada pedido começa do zero."""
    req = urllib.request.Request(url, headers={"User-Agent": IDENTIDADE, "Accept-Language": "pt-BR"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.geturl(), r.read(3_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, url, ""


def link_limpo(link: str) -> str:
    """Endereço do produto sem o código de afiliado nem outros parâmetros."""
    p = urlsplit(link)
    return urlunsplit(("https", p.netloc, p.path, "", ""))


def do_mercado_livre(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return urlsplit(url).scheme == "https" and any(host == h or host.endswith("." + h) for h in HOSTS_ML)


def _numero(v) -> float | None:
    try:
        n = float(str(v).replace(",", "."))
        return n if 0 < n < 1_000_000 else None
    except (TypeError, ValueError):
        return None


def precos_na_pagina(html: str) -> dict:
    """Procura o preço de dois jeitos que as lojas costumam publicar para o Google."""
    achados: dict = {}
    for bloco in re.findall(r'<script[^>]+type="application/ld\+json"[^>]*>(.*?)</script>', html, re.S | re.I):
        try:
            dados = json.loads(unescape(bloco.strip()))
        except ValueError:
            continue
        for d in dados if isinstance(dados, list) else [dados]:
            if not isinstance(d, dict):
                continue
            ofertas = d.get("offers")
            for o in ofertas if isinstance(ofertas, list) else [ofertas]:
                if isinstance(o, dict):
                    n = _numero(o.get("price") or o.get("lowPrice"))
                    if n and "dados_estruturados" not in achados:
                        achados["dados_estruturados"] = n
    m = re.search(r'itemprop="price"\s+content="([\d.,]+)"', html) or re.search(r'content="([\d.,]+)"\s+itemprop="price"', html)
    if m and _numero(m.group(1)):
        achados["meta_preco"] = _numero(m.group(1))
    return achados


def titulo_da_pagina(html: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    return " ".join(unescape(m.group(1)).split())[:90] if m else "(sem título)"


def parece_bloqueio(codigo: int, url_final: str, html: str) -> str | None:
    if codigo in (403, 429) or codigo >= 500:
        return f"o site respondeu com o código {codigo}"
    if codigo != 200:
        return f"resposta inesperada (código {codigo})"
    if not do_mercado_livre(url_final):
        return "o site mandou para outro endereço"
    sinal = next((s for s in SINAIS_BLOQUEIO if s in url_final.lower()), None) or ("captcha" if "captcha" in titulo_da_pagina(html).lower() else None)
    if sinal:
        return f"apareceu uma tela de verificação ({sinal})"
    return None


def escolher(lista: dict) -> list[dict]:
    """1 produto de cada categoria, até 5."""
    escolhidos = []
    for cat in lista.get("categorias") or []:
        for item in cat.get("itens") or []:
            link = link_limpo(str(item.get("link") or ""))
            if do_mercado_livre(link):
                escolhidos.append({"titulo": str(item.get("titulo") or "")[:70], "categoria": cat.get("nome"), "link": link})
                break
        if len(escolhidos) >= QUANTOS:
            break
    return escolhidos


def main() -> int:
    print("Teste de preços do Baixou\n")
    codigo, _, texto = baixar(LISTA)
    if codigo != 200:
        print(f"Não consegui baixar a lista de produtos do Baixou (código {codigo}).")
        return 1
    produtos = escolher(json.loads(texto))
    print(f"{len(produtos)} produtos escolhidos. Uma página a cada {PAUSA_S} segundos...\n")
    ok = 0
    for n, p in enumerate(produtos, 1):
        if n > 1:
            time.sleep(PAUSA_S)
        cod, final, html = baixar(p["link"])
        print(f"[{n}] {p['categoria']}: {p['titulo']}")
        motivo = parece_bloqueio(cod, final, html)
        if motivo:
            print(f"    PAROU: {motivo}. Não vou tentar de novo.")
            break
        precos = precos_na_pagina(html)
        print(f"    página: {titulo_da_pagina(html)}")
        if precos:
            ok += 1
            print("    preço: " + ", ".join(f"R$ {v:.2f} ({k})" for k, v in precos.items()))
        else:
            print("    preço: não encontrado na página")
    print(f"\nResultado: preço encontrado em {ok} de {len(produtos)} produtos.")
    print("Copie todo este texto (ou tire um print) e mande para o Claude.")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(errors="replace")
    except AttributeError:
        pass
    try:
        main()
    except Exception as e:  # mostra o erro em vez de fechar a janela
        print(f"\nErro: {type(e).__name__}: {e}")
    input("\nPressione Enter para fechar...")
