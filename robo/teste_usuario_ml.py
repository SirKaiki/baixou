"""Teste único: o token do LOGIN do dono libera o preço dos anúncios que o token do aplicativo não libera?

Uso (só pelo GitHub Actions, workflow "Teste do login no Mercado Livre"):
  o dono autoriza o app no navegador, copia o código da barra de endereço (?code=TG-...) e roda o workflow.

Segurança:
- o código vale uma vez só, por poucos minutos, e não serve sem a Secret Key (que só o GitHub tem);
- o token e o refresh token ficam só na memória deste processo: nada é gravado, impresso nem guardado;
- o resultado diz só "funcionou ou não" e quantos itens vieram (nenhum dado da conta, nome ou e-mail).
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ml import ClienteML, ErroML  # noqa: E402

REDIRECT = "https://sirkaiki.github.io/baixou/"
CODIGO_VALIDO = re.compile(r"TG-[A-Za-z0-9-]{10,120}")
ITEM_CONHECIDO = "MLB5441069615"
ID_ML = re.compile(r"MLB[0-9]{5,15}")
CATEGORIA = "MLB1055"


def testar(cliente: ClienteML) -> list[tuple[str, bool, str]]:
    saida = []

    def t(nome, caminho, resumo):
        try:
            r = cliente._requisicao("GET", caminho, tentativas=1)
        except ErroML as e:
            saida.append((nome, False, str(e).split(" em ")[0]))
            return None
        try:
            saida.append((nome, True, resumo(r)))
        except (AttributeError, IndexError, KeyError, TypeError):
            saida.append((nome, True, "respondeu, em formato inesperado"))
        return r if isinstance(r, dict) else None

    t("conta do usuário (/users/me)", "/users/me", lambda r: "ok")
    t("busca por categoria (/sites/MLB/search)", f"/sites/MLB/search?category={CATEGORIA}&limit=5",
      lambda r: f"{len(r.get('results') or [])} resultados")
    dest = t("mais vendidos (/highlights)", f"/highlights/MLB/category/{CATEGORIA}",
             lambda r: f"{len(r.get('content') or [])} produtos")
    produto = next((c.get("id") for c in (dest or {}).get("content") or []
                    if isinstance(c, dict) and c.get("type") == "PRODUCT" and ID_ML.fullmatch(str(c.get("id")))), None)
    item = ITEM_CONHECIDO
    if produto:
        p = t("produto do catálogo (/products/ID)", f"/products/{produto}",
              lambda r: "com preço (buy box)" if (r.get("buy_box_winner") or {}).get("price") else "sem preço")
        o = t("ofertas do produto (/products/ID/items)", f"/products/{produto}/items",
              lambda r: f"{len(r.get('results') or [])} ofertas, preço: {'sim' if any(x.get('price') for x in r.get('results') or []) else 'não'}")
        item = ((p or {}).get("buy_box_winner") or {}).get("item_id") \
            or next((x.get("item_id") for x in (o or {}).get("results") or [] if x.get("item_id")), None) or item
        item = item if ID_ML.fullmatch(str(item)) else ITEM_CONHECIDO
    t("um anúncio (/items/ID)", f"/items/{item}",
      lambda r: f"preço: {'sim' if r.get('price') else 'não'}, preço cheio: {'sim' if r.get('original_price') else 'não'}")
    t("vários anúncios (/items/bulk)", f"/items/bulk?ids={item}",
      lambda r: f"código {(r or [{}])[0].get('code') or (r or [{}])[0].get('status_code')}")
    t("preços do anúncio (/items/ID/prices)", f"/items/{item}/prices", lambda r: f"{len(r.get('prices') or [])} preços")
    return saida


def main() -> int:
    codigo = (os.environ.get("CODIGO") or "").strip()
    if not CODIGO_VALIDO.fullmatch(codigo):
        print("Código inválido: copie da barra de endereço só a parte depois de code= (começa com TG-).")
        return 1
    cliente = ClienteML(os.environ["ML_CLIENT_ID"], os.environ["ML_CLIENT_SECRET"])
    try:
        cliente.trocar_codigo(codigo, REDIRECT)
    except (ErroML, KeyError) as e:
        print(f"Não deu para trocar o código pelo token ({str(e).split(' em ')[0]}). O código vale ~10 minutos e uma vez só: gere outro e rode de novo.")
        return 1
    linhas = ["## Teste do login no Mercado Livre", "", "| Consulta | Resultado |", "|---|---|"]
    for nome, ok, det in testar(cliente):
        linhas.append(f"| {nome} | {'✅' if ok else '❌'} {det} |")
    cliente.token = cliente.refresh_token = None  # nada sai deste processo
    texto = "\n".join(linhas)
    print(texto)
    resumo = os.environ.get("GITHUB_STEP_SUMMARY")
    if resumo:
        with open(resumo, "a", encoding="utf-8") as f:
            f.write(texto + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
