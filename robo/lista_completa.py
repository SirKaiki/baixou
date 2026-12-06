"""Lista de links de todos os produtos que a API oficial do Mercado Livre deixa ver (dados/links_produtos.txt).

Serve para conferir preços à mão, um por um. Não aparece no site.

De onde vêm os produtos (tudo pela API oficial, nada de ler as páginas do site):
- os 20 mais vendidos de CADA categoria e subcategoria, em todos os níveis (/highlights);
- os produtos do catálogo ligados aos termos de busca em alta (/trends + /products/search);
- a vitrine do site (site/data/mais_vendidos.json).

A varredura é feita aos poucos: cada rodada trabalha no máximo TEMPO_MAX_S segundos, com pausa entre as consultas,
e continua de onde parou na rodada seguinte (dados/lista_estado.json). Quando passa por todas as categorias,
começa uma nova volta (no máximo uma por semana; os termos em alta são renovados todo dia). Produto que não aparece mais em nenhuma lista há VALIDADE_D dias sai da lista.
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

import guardiao as g  # noqa: E402
from mais_vendidos import chave_nome  # noqa: E402
from ml import ClienteML, ErroBloqueio, ErroML  # noqa: E402

RAIZ = Path(__file__).resolve().parent.parent
ARQ_ESTADO = RAIZ / "dados" / "lista_estado.json"
ARQ_LISTA = RAIZ / "dados" / "links_produtos.txt"
ARQ_JSON = RAIZ / "dados" / "lista_produtos.json"  # a mesma lista, para outros programas (ex.: o repositório banco_ML)
ARQ_MV = RAIZ / "site" / "data" / "mais_vendidos.json"

TEMPO_MAX_S = 480
PAUSA_S = 0.2
VALIDADE_D = 21
INTERVALO_VOLTA_D = 7
TENDENCIAS_H = 24
MAX_TERMOS = 150
MAX_ERROS = 25          # muitas falhas seguidas numa rodada: para e tenta na próxima
EM_ALTA = "Termos em alta"
BRASILIA = timezone(timedelta(hours=-3))


def _ler(caminho: Path, padrao):
    try:
        return json.loads(caminho.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return padrao


def estado_vazio() -> dict:
    return {"fila": [], "ciclos": 0, "volta_iniciada_em": None, "tendencias_em": None, "cats": {}, "produtos": {}}


def _guardar(estado: dict, pid: str, nome: str, grupo: str, origem: str, posicao: int, hoje: str) -> None:
    """Guarda o produto; se ele já está na lista, fica a melhor posição (o 1º de uma subcategoria vale mais que o 15º)."""
    atual = estado["produtos"].get(pid)
    if atual and atual[3] <= posicao:
        atual[4] = hoje
        if not atual[0] and nome:
            atual[0] = nome
        return
    estado["produtos"][pid] = [nome or (atual[0] if atual else ""), grupo, origem, posicao, hoje]


class Rodada:
    def __init__(self, cliente: ClienteML, estado: dict, agora: datetime, tempo_max: float = TEMPO_MAX_S, pausa: float = PAUSA_S):
        self.c, self.e, self.agora = cliente, estado, agora
        self.hoje = agora.date().isoformat()
        self.fim = time.time() + tempo_max
        self.pausa = pausa
        self.erros = 0
        self.novos = 0

    def tem_tempo(self) -> bool:
        return time.time() < self.fim and self.erros < MAX_ERROS

    def _chamar(self, fn, *args):
        """Uma consulta à API, com pausa. Devolve None se a porta estiver fechada (403) ou der erro."""
        time.sleep(self.pausa)
        try:
            return fn(*args)
        except ErroBloqueio:
            return None
        except ErroML as e:
            if "HTTP 404" not in str(e):  # categoria sem ranking não é falha
                self.erros += 1
            return None

    def tendencias(self) -> None:
        try:
            ultima = datetime.fromisoformat(self.e["tendencias_em"])
            if ultima > self.agora - timedelta(hours=TENDENCIAS_H):
                return
        except (TypeError, ValueError):
            pass
        termos = list(self._chamar(self.c.tendencias) or [])
        for raiz in self._chamar(self.c.categorias_raiz) or []:
            if len(termos) >= MAX_TERMOS or not self.tem_tempo():
                break
            termos += self._chamar(self.c.tendencias, raiz["id"]) or []
        vistos = set()
        for termo in termos[:MAX_TERMOS]:
            if not self.tem_tempo():
                return  # tenta de novo na próxima rodada
            if termo.lower() in vistos:
                continue
            vistos.add(termo.lower())
            for pos, p in enumerate(self._chamar(self.c.buscar_produtos, termo) or [], 1):
                if g.id_seguro(p["id"]) and p.get("status", "active") == "active":
                    self.novos += p["id"] not in self.e["produtos"]
                    _guardar(self.e, p["id"], str(p.get("name") or "")[:200], EM_ALTA, f"em alta: {termo}", 100 + pos, self.hoje)
        self.e["tendencias_em"] = self.agora.isoformat(timespec="minutes")

    def categorias(self) -> None:
        fila = self.e["fila"]
        nova_volta = not fila  # uma volta que termina nesta rodada só recomeça na próxima
        while self.tem_tempo():
            if not fila:
                if not nova_volta or self._volta_recente():
                    return
                nova_volta = False
                raizes = self._chamar(self.c.categorias_raiz) or []
                if not raizes:
                    return
                fila += [r["id"] for r in raizes]
                self.e["ciclos"] += 1
                self.e["volta_iniciada_em"] = self.agora.isoformat(timespec="minutes")
            cid = fila[0]
            if not g.id_seguro(cid):
                fila.pop(0)
                continue
            if not self._visitar(cid):
                return  # acabou o tempo no meio: a categoria continua na frente da fila
            fila.pop(0)

    def _volta_recente(self) -> bool:
        """Uma volta completa só recomeça INTERVALO_VOLTA_D dias depois de começar: a lista não incha o repositório à toa."""
        try:
            return datetime.fromisoformat(self.e["volta_iniciada_em"]) > self.agora - timedelta(days=INTERVALO_VOLTA_D)
        except (TypeError, ValueError):
            return False

    def _visitar(self, cid: str) -> bool:
        info = self.e["cats"].get(cid)
        if not info or info.get("volta") != self.e["ciclos"]:
            cat = self._chamar(self.c.categoria, cid)
            if cat is None:
                return True  # categoria fechada ou com erro: segue
            caminho = [str(p.get("name") or "") for p in cat.get("path_from_root") or [] if isinstance(p, dict)]
            filhas = [f["id"] for f in cat.get("children_categories") or [] if isinstance(f, dict) and g.id_seguro(f.get("id"))]
            info = {"nome": str(cat.get("name") or cid)[:80], "raiz": (caminho or [str(cat.get("name") or cid)])[0][:80],
                    "volta": self.e["ciclos"]}
            self.e["cats"][cid] = info
            self.e["fila"] += [f for f in filhas if f not in self.e["fila"]]
        ranking = self._chamar(self.c.mais_vendidos, cid) or []
        for pos, item in enumerate(ranking, 1):
            pid = item["id"]
            if item.get("type") != "PRODUCT" or not g.id_seguro(pid):
                continue
            if pid not in self.e["produtos"] or not self.e["produtos"][pid][0]:
                if not self.tem_tempo():
                    return False
                bruto = self._chamar(self.c.produto, pid)
                if not bruto or bruto.get("status", "active") != "active" or not bruto.get("name"):
                    continue
                self.novos += pid not in self.e["produtos"]
                nome = str(bruto["name"])[:200]
            else:
                nome = self.e["produtos"][pid][0]
            _guardar(self.e, pid, nome, info["raiz"], f"{pos}º em {info['nome']}", pos, self.hoje)
        return True


def podar(estado: dict, agora: datetime) -> None:
    limite = (agora - timedelta(days=VALIDADE_D)).date().isoformat()
    for pid in [p for p, d in estado["produtos"].items() if not isinstance(d, list) or len(d) != 5 or d[4] < limite]:
        del estado["produtos"][pid]
    usadas = set(estado["fila"])
    for cid in [c for c, d in estado["cats"].items() if c not in usadas and d.get("volta", 0) < estado["ciclos"] - 1]:
        del estado["cats"][cid]


def _link(pid: str) -> str:
    return f"https://www.mercadolivre.com.br/p/{pid}"


def montar(estado: dict, mv: dict, agora: datetime, ids_site: dict | None = None) -> dict:
    """A lista por categoria. Cadastros diferentes com o mesmo nome aparecem uma vez só."""
    grupos: dict[str, list[tuple[int, str, str, str]]] = {}
    vistos_id, vistos_nome = set(), set()

    def por(grupo, posicao, origem, nome, link, pid):
        chave = chave_nome(nome)
        if pid in vistos_id or not nome or chave in vistos_nome:
            return
        vistos_id.add(pid)
        vistos_nome.add(chave)
        grupos.setdefault(grupo, []).append((posicao, origem, nome, link))

    # primeiro a vitrine do site (os de melhor posição), depois a varredura.
    # As categorias do site têm nome curto ("Beleza"); na lista vale o nome do Mercado Livre ("Beleza e Cuidado Pessoal").
    def grupo_site(nome):
        info = estado["cats"].get((ids_site or {}).get(nome, ""))
        return info["raiz"] if info else nome

    for c in mv.get("categorias") or []:
        for i in (c.get("itens") or []) if isinstance(c, dict) else []:
            p = urlsplit(str(i.get("link") or "")) if isinstance(i, dict) else None
            if p and p.hostname and p.hostname.endswith("mercadolivre.com.br"):
                pos = i.get("pos") if isinstance(i.get("pos"), int) else 99
                por(grupo_site(str(c.get("nome"))), pos, f"{pos}º em {i.get('sub') or c.get('nome')}",
                    str(i.get("titulo") or ""), urlunsplit(("https", p.netloc, p.path, "", "")), str(i.get("id")))
    for pid, (nome, grupo, origem, posicao, _) in sorted(estado["produtos"].items(), key=lambda kv: kv[1][3]):
        por(grupo or "Outros", posicao, origem, nome, _link(pid), pid)

    ordem = sorted((k for k in grupos if k != EM_ALTA), key=lambda k: k.lower()) + ([EM_ALTA] if EM_ALTA in grupos else [])
    return {
        "atualizado_em": agora.isoformat(timespec="minutes"),
        "volta": estado["ciclos"],
        "faltam": len(estado["fila"]),
        "total": sum(len(v) for v in grupos.values()),
        "grupos": [{"nome": g_, "itens": [{"origem": o, "nome": n, "link": l} for _, o, n, l in sorted(grupos[g_], key=lambda x: (x[0], x[1]))]}
                   for g_ in ordem],
    }


def texto(estado: dict, mv: dict, agora: datetime, ids_site: dict | None = None, lista: dict | None = None) -> str:
    lista = lista or montar(estado, mv, agora, ids_site)
    faltam = lista["faltam"]
    linhas = ["Baixou: produtos do Mercado Livre (pela API oficial)",
              f"Atualizado em {agora.astimezone(BRASILIA).strftime('%d/%m/%Y %H:%M')} (horário de Brasília). {lista['total']} produtos.",
              f"Varredura: volta {lista['volta']}, faltam {faltam} categorias para completar esta volta." if faltam
              else f"Varredura: volta {lista['volta']} completa.",
              "Links sem código de afiliado, só para conferir o preço.", ""]
    for grupo in lista["grupos"]:
        linhas += [f"== {grupo['nome']} ({len(grupo['itens'])}) ==", ""]
        for i in grupo["itens"]:
            linhas += [f"{i['origem']} | {i['nome']}", i["link"], ""]
    return "\n".join(linhas)


def main() -> int:
    if not (os.environ.get("ML_CLIENT_ID") and os.environ.get("ML_CLIENT_SECRET")):
        print("Sem as chaves do Mercado Livre: nada a fazer.")
        return 0
    agora = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    estado = {**estado_vazio(), **_ler(ARQ_ESTADO, {})}
    cliente = ClienteML(os.environ["ML_CLIENT_ID"], os.environ["ML_CLIENT_SECRET"], os.environ.get("ML_REFRESH_TOKEN") or None)
    cliente.autenticar()
    r = Rodada(cliente, estado, agora)
    r.tendencias()
    r.categorias()
    podar(estado, agora)
    ARQ_ESTADO.parent.mkdir(parents=True, exist_ok=True)
    ARQ_ESTADO.write_text(json.dumps(estado, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    ids_site = {c.get("nome"): c.get("id") for c in _ler(RAIZ / "config.json", {}).get("categorias", []) if isinstance(c, dict)}
    lista = montar(estado, _ler(ARQ_MV, {}), agora, ids_site)
    ARQ_LISTA.write_text(texto(estado, {}, agora, lista=lista), encoding="utf-8")
    ARQ_JSON.write_text(json.dumps(lista, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"Lista: {len(estado['produtos'])} produtos na varredura, {r.novos} novos nesta rodada; "
          f"volta {estado['ciclos']}, {len(estado['fila'])} categorias na fila; "
          f"{cliente.chamadas} consultas, {cliente.erros} erros, {cliente.bloqueios} portas fechadas.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
