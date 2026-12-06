"""Vitrine "Mais vendidos no Mercado Livre": produtos reais, sem preço.

O Mercado Livre fecha o preço para apps de terceiros, mas libera o ranking oficial dos 20 mais vendidos
(/highlights) por categoria e subcategoria, e o nome e as fotos de cada produto do catálogo (/products/ID).
Com isso o robô monta uma vitrine real, sem inventar preço nem desconto: o botão leva à página do produto
no Mercado Livre (com o link de afiliado), onde a pessoa vê o preço do momento.

Sem duplicatas:
- o mesmo produto vendido por vários vendedores é um só "produto do catálogo" (mesmo ID);
- o mesmo produto em duas listas (categoria e subcategoria) entra uma vez só, na melhor posição;
- cadastros diferentes com o mesmo nome (mesma marca, modelo e tamanho) também entram uma vez só.
Tamanhos diferentes (50 ml e 100 ml) têm nomes diferentes e continuam separados.

Para não pesar na API: o ranking é refeito no máximo a cada 6 horas, os dados de cada produto ficam guardados
por 7 dias (dados/produtos_ml.json) e cada atualização tem um limite de tempo. Nada aqui aciona o freio.
"""
from __future__ import annotations

import re
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit, urlunsplit

import guardiao as g
from ml import ClienteML, ErroML

INTERVALO_H = 6
VALIDADE_PRODUTO_D = 7
POR_CATEGORIA = 30
SUBCATEGORIAS = 8
TEMPO_MAX_S = 240


UNIDADES = r"(ml|l|g|kg|mg|cm|mm|m|gb|tb|mah|w|v|pol|un|pcs|pecas)"


def chave_nome(nome: str) -> str:
    """Nome normalizado para achar cadastros repetidos: sem acento, minúsculo, só letras e números,
    com número e unidade juntos ("100 ml" = "100ml"), para "Perfume X 100ml" e "Perfume X 100 ml" serem o mesmo."""
    s = unicodedata.normalize("NFD", nome or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"(\d)[\s,.]*" + UNIDADES + r"\b", r"\1\2", s)
    return " ".join(re.findall(r"[a-z0-9]+", s))


# Características que viram filtro no site (cor, volume, tamanho...). Ficam de fora os códigos (GTIN, SKU),
# a marca e o modelo (que já têm lugar próprio ou são únicos por produto) e dados de embalagem, garantia e registro.
ATRIB_IGNORADOS = re.compile(
    r"^(BRAND|MODEL|ALPHANUMERIC_MODEL|ALPHANUMERIC_MODELS|GTIN|MPN|SELLER_SKU|ITEM_CONDITION|SALE_FORMAT|PRODUCT_DATA_SOURCE|"
    r"EXCLUSIVE_CHANNEL|CUSTOM_.*|PACKAGE_.*|SHIPMENT_.*|.*_CODE|.*CERTIFICAT.*|.*REGISTRATION.*|.*WARRANTY.*|ANATEL.*|INMETRO.*|"
    r"IS_.*|HAS_.*|WITH_.*|INCLUDES_.*|.*_ID)$")
VALORES_VAZIOS = {"sim", "não", "nao", "n/a", "na", "não se aplica", "nao se aplica", "outro", "outros", "-"}
MAX_ATRIBUTOS = 15


def _atributos(bruto: dict) -> dict:
    """{"Cor": "Preto", "Volume": "100 mL", ...}: só textos curtos, que servem de filtro."""
    saida: dict[str, str] = {}
    for a in bruto.get("attributes") or []:
        if len(saida) >= MAX_ATRIBUTOS:
            break
        if not isinstance(a, dict):
            continue
        aid, nome, valor = str(a.get("id") or ""), a.get("name"), a.get("value_name")
        if not isinstance(nome, str) or not isinstance(valor, str) or ATRIB_IGNORADOS.match(aid):
            continue
        nome, valor = " ".join(nome.split()), " ".join(valor.split())
        if not (2 <= len(nome) <= 30 and 1 <= len(valor) <= 30) or valor.lower() in VALORES_VAZIOS:
            continue
        if re.fullmatch(r"[\d\s./-]{8,}", valor) or nome in saida:  # parece código, ou repetido
            continue
        saida[nome] = valor
    return saida


def precisa_atualizar(atual: dict, agora: datetime) -> bool:
    try:
        return datetime.fromisoformat(atual["gerado_em"]) <= agora - timedelta(hours=INTERVALO_H) or atual.get("parcial")
    except (KeyError, TypeError, ValueError):
        return True


def _dados_produto(cliente: ClienteML, pid: str, cache: dict, agora: datetime) -> dict | None:
    """Nome, foto, marca, características e link do produto (do cache, se tiver menos de 7 dias)."""
    guardado = cache.get(pid)
    if guardado and "atributos" in guardado:  # guardados antes dos filtros não têm as características: busca de novo
        try:
            if datetime.fromisoformat(guardado["em"]) > agora - timedelta(days=VALIDADE_PRODUTO_D):
                return guardado
        except (KeyError, ValueError):
            pass
    try:
        bruto = cliente.produto(pid)
    except ErroML:
        return None
    fotos = [g.foto_segura((f.get("secure_url") or f.get("url") or "").replace("http://", "https://"))
             for f in bruto.get("pictures") or [] if isinstance(f, dict)]
    dados = {
        "em": agora.isoformat(timespec="minutes"),
        "nome": str(bruto.get("name") or "")[:200],
        "foto": next((f for f in fotos if f), ""),
        "marca": next((str(a.get("value_name"))[:60] for a in bruto.get("attributes") or []
                       if isinstance(a, dict) and a.get("id") == "BRAND" and a.get("value_name")), None),
        "permalink": str(bruto.get("permalink") or f"https://www.mercadolivre.com.br/p/{pid}"),
        "ativo": bruto.get("status", "active") == "active",
        "atributos": _atributos(bruto),
    }
    cache[pid] = dados
    return dados


def _rankings(cliente: ClienteML, cat: dict, alertas: list) -> list[tuple[str, str | None, int]]:
    """(produto, subcategoria, posição) das listas da categoria e das maiores subcategorias,
    intercaladas por posição (1º de cada lista, depois 2º...) para a vitrine variar."""
    listas: list[list[tuple[str, str | None, int]]] = []
    try:
        listas.append([(c["id"], None, i + 1) for i, c in enumerate(cliente.mais_vendidos(cat["id"])) if c.get("type") == "PRODUCT"])
    except ErroML as e:
        alertas.append(f"Mais vendidos: falha em {cat['nome']} ({e}).")
    try:
        filhas = sorted(cliente.subcategorias(cat["id"]), key=lambda c: -(c.get("total_items_in_this_category") or 0))
    except ErroML:
        filhas = []
    for filha in filhas[:SUBCATEGORIAS]:
        try:
            nome = str(filha.get("name") or "")[:60] or None
            listas.append([(c["id"], nome, i + 1) for i, c in enumerate(cliente.mais_vendidos(filha["id"])) if c.get("type") == "PRODUCT"])
        except ErroML:
            continue
    saida = []
    for pos in range(max((len(l) for l in listas), default=0)):
        saida += [l[pos] for l in listas if pos < len(l)]
    return saida


def coletar(cliente: ClienteML, cfg: dict, cache: dict, agora: datetime, alertas: list,
            matt_word: str | None, matt_tool: str | None) -> dict:
    inicio = time.time()
    bloqueadas = [b.lower() for b in cfg["guardiao"]["palavras_bloqueadas"]]
    vistos_id, vistos_nome = set(), set()
    categorias, parcial = [], False
    for cat in cfg["categorias"]:
        if time.time() - inicio > TEMPO_MAX_S:
            parcial = True
            break
        itens = []
        for pid, sub, pos in _rankings(cliente, cat, alertas):
            if len(itens) >= POR_CATEGORIA:
                break
            if time.time() - inicio > TEMPO_MAX_S:
                parcial = True
                break
            if pid in vistos_id or not g.id_seguro(pid):
                continue
            d = _dados_produto(cliente, pid, cache, agora)
            if not d or not d["ativo"] or not d["nome"] or not d["foto"]:
                continue
            chave = chave_nome(d["nome"])
            if chave in vistos_nome or any(b in d["nome"].lower() for b in bloqueadas):
                continue
            link = g.link_afiliado(d["permalink"], matt_word, matt_tool)
            if g.checar_link(link, exige_afiliado=True):
                continue
            vistos_id.add(pid)
            vistos_nome.add(chave)
            itens.append({"id": pid, "titulo": d["nome"], "foto": d["foto"], "marca": d["marca"],
                          "sub": sub, "pos": pos, "link": link, "atr": d.get("atributos") or {}})
        if itens:
            categorias.append({"nome": cat["nome"], "itens": itens})
    return {"gerado_em": agora.isoformat(timespec="minutes"), "parcial": parcial, "categorias": categorias}


def podar_cache(cache: dict, agora: datetime) -> None:
    limite = agora - timedelta(days=VALIDADE_PRODUTO_D * 4)
    for pid in [p for p, d in cache.items() if not isinstance(d, dict) or d.get("em", "") < limite.isoformat(timespec="minutes")]:
        cache.pop(pid, None)


BRASILIA = timezone(timedelta(hours=-3))


def lista_txt(mv: dict) -> str:
    """Lista em texto de todos os produtos da vitrine, com o link limpo (sem código de afiliado),
    para conferir os preços à mão, um por um."""
    try:
        quando = datetime.fromisoformat(mv["gerado_em"]).astimezone(BRASILIA).strftime("%d/%m/%Y %H:%M")
    except (KeyError, TypeError, ValueError):
        quando = "?"
    cats = [c for c in mv.get("categorias") or [] if isinstance(c, dict) and c.get("itens")]
    total = sum(len(c["itens"]) for c in cats)
    linhas = ["Baixou: produtos mais vendidos do Mercado Livre",
              f"Atualizado em {quando} (horário de Brasília). {total} produtos.",
              "Links sem código de afiliado, só para conferir o preço.", ""]
    for c in cats:
        linhas += [f"== {c.get('nome')} ({len(c['itens'])}) ==", ""]
        for i in c["itens"]:
            p = urlsplit(str(i.get("link") or ""))
            link = urlunsplit(("https", p.netloc, p.path, "", ""))
            linhas += [f"{i.get('pos')}º em {i.get('sub') or c.get('nome')} | {i.get('titulo')}", link, ""]
    return "\n".join(linhas)
