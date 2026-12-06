"""Cliente simples da API do Mercado Livre (só leitura, só biblioteca padrão)."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.mercadolibre.com"


class ErroML(Exception):
    pass


class ErroBloqueio(ErroML):
    """HTTP 403: a consulta existe, mas o Mercado Livre não libera para este app (permissão, não falha da API).
    Conta em "bloqueios", não em "erros": uma porta fechada de propósito não deve acionar o freio de emergência."""


class ClienteML:
    def __init__(self, client_id: str, client_secret: str, refresh_token: str | None = None, site: str = "MLB"):
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self.site = site
        self.token: str | None = None
        self.chamadas = 0
        self.erros = 0
        self.bloqueios = 0
        self.novo_refresh_token: str | None = None
        self._reputacoes: dict[str, str | None] = {}

    # ----- infraestrutura -----

    def _requisicao(self, metodo: str, caminho: str, dados: dict | None = None, autenticar: bool = True, tentativas: int = 3):
        url = caminho if caminho.startswith("http") else API + caminho
        corpo = urllib.parse.urlencode(dados).encode() if dados else None
        cabecalhos = {"Accept": "application/json", "User-Agent": "baixou-robo/1.0"}
        if dados:
            cabecalhos["Content-Type"] = "application/x-www-form-urlencoded"
        if autenticar and self.token:
            cabecalhos["Authorization"] = f"Bearer {self.token}"
        ultimo = None
        for tentativa in range(tentativas):
            self.chamadas += 1
            try:
                req = urllib.request.Request(url, data=corpo, headers=cabecalhos, method=metodo)
                with urllib.request.urlopen(req, timeout=20) as resp:
                    return json.loads(resp.read().decode())
            except urllib.error.HTTPError as e:
                # O corpo do erro diz o motivo (ex.: PA_UNAUTHORIZED_RESULT_FROM_POLICIES = falta permissão funcional).
                motivo = ""
                try:
                    erro = json.loads(e.read().decode()[:2000])
                    motivo = str(erro.get("code") or erro.get("error") or "")[:60] if isinstance(erro, dict) else ""
                except Exception:  # corpo vazio ou não-JSON
                    pass
                ultimo = f"HTTP {e.code}{' ' + motivo if motivo else ''} em {caminho.split('?')[0]}"
                if e.code == 403:
                    self.bloqueios += 1
                    raise ErroBloqueio(ultimo)
                if e.code in (429, 500, 502, 503, 504):
                    time.sleep(2 * (tentativa + 1))
                    continue
                break
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
                ultimo = f"{type(e).__name__} em {caminho.split('?')[0]}"
                time.sleep(2 * (tentativa + 1))
        self.erros += 1
        raise ErroML(ultimo or "falha desconhecida")

    def autenticar(self) -> None:
        """Tenta o token de aplicativo; se não der, usa o refresh token (se houver)."""
        try:
            r = self._requisicao("POST", "/oauth/token", {
                "grant_type": "client_credentials",
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            }, autenticar=False, tentativas=2)
            self.token = r["access_token"]
            return
        except (ErroML, KeyError):
            if not self.refresh_token:
                raise ErroML("não foi possível obter o token de acesso do Mercado Livre")
        r = self._requisicao("POST", "/oauth/token", {
            "grant_type": "refresh_token",
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "refresh_token": self.refresh_token,
        }, autenticar=False, tentativas=2)
        self.token = r["access_token"]
        if r.get("refresh_token") and r["refresh_token"] != self.refresh_token:
            self.novo_refresh_token = r["refresh_token"]

    def trocar_codigo(self, codigo: str, redirect_uri: str) -> None:
        """Troca o código de autorização (login do dono no navegador) por um token de usuário.
        O refresh token que vier junto fica só na memória (self.refresh_token); quem chama decide se guarda."""
        r = self._requisicao("POST", "/oauth/token", {
            "grant_type": "authorization_code",
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "code": codigo,
            "redirect_uri": redirect_uri,
        }, autenticar=False, tentativas=1)
        self.token = r["access_token"]
        self.refresh_token = r.get("refresh_token")

    # ----- dados -----

    def buscar_categoria(self, categoria: str, paginas: int) -> list[dict]:
        itens = []
        for pagina in range(paginas):
            q = urllib.parse.urlencode({"category": categoria, "limit": 50, "offset": 50 * pagina})
            r = self._requisicao("GET", f"/sites/{self.site}/search?{q}")
            itens += r.get("results", [])
            if len(r.get("results", [])) < 50:
                break
        return itens

    def mais_vendidos(self, categoria: str) -> list[dict]:
        """Os 20 mais vendidos da categoria: [{"id", "type" (ITEM, PRODUCT ou USER_PRODUCT), "position"}]."""
        r = self._requisicao("GET", f"/highlights/{self.site}/category/{urllib.parse.quote(categoria)}", tentativas=2)
        return [c for c in (r or {}).get("content") or [] if isinstance(c, dict) and isinstance(c.get("id"), str)]

    def produto(self, produto_id: str) -> dict:
        """Produto do catálogo; quando existe, "buy_box_winner" diz qual anúncio vende e por quanto."""
        return self._requisicao("GET", f"/products/{urllib.parse.quote(produto_id)}", tentativas=2) or {}

    def ofertas_produto(self, produto_id: str) -> list[dict]:
        """Anúncios que vendem um produto do catálogo (cada um com item_id e preço)."""
        r = self._requisicao("GET", f"/products/{urllib.parse.quote(produto_id)}/items", tentativas=2)
        return [x for x in (r or {}).get("results") or [] if isinstance(x, dict)]

    def itens(self, ids: list[str]) -> list[dict]:
        """Busca até 20 anúncios por chamada; ignora os que vierem com erro.
        Usa /items/bulk (o antigo /items?ids= foi descontinuado; o campo "code" virou "status_code")."""
        saida = []
        for i in range(0, len(ids), 20):
            lote = ",".join(ids[i:i + 20])
            r = self._requisicao("GET", f"/items/bulk?ids={lote}")
            saida += [x["body"] for x in r if isinstance(x, dict) and (x.get("status_code") or x.get("code")) == 200 and isinstance(x.get("body"), dict)]
        return saida

    def subcategorias(self, categoria_id: str) -> list[dict]:
        """Filhas diretas da categoria: [{"id", "name", "total_items_in_this_category"}]."""
        r = self._requisicao("GET", f"/categories/{urllib.parse.quote(categoria_id)}", tentativas=2)
        return [c for c in (r or {}).get("children_categories") or [] if isinstance(c, dict) and c.get("id")]

    def categoria(self, categoria_id: str) -> dict:
        """Categoria completa: nome, caminho desde a raiz e filhas."""
        r = self._requisicao("GET", f"/categories/{urllib.parse.quote(categoria_id)}", tentativas=2)
        return r if isinstance(r, dict) else {}

    def categorias_raiz(self) -> list[dict]:
        r = self._requisicao("GET", f"/sites/{self.site}/categories", tentativas=2)
        return [c for c in r or [] if isinstance(c, dict) and c.get("id")]

    def tendencias(self, categoria_id: str | None = None) -> list[str]:
        """Termos de busca em alta (no site todo ou numa categoria)."""
        caminho = f"/trends/{self.site}" + (f"/{urllib.parse.quote(categoria_id)}" if categoria_id else "")
        r = self._requisicao("GET", caminho, tentativas=2)
        return [str(t["keyword"])[:80] for t in r or [] if isinstance(t, dict) and t.get("keyword")]

    def buscar_produtos(self, termo: str, limite: int = 50) -> list[dict]:
        """Busca no catálogo de produtos (não nos anúncios): [{"id", "name", ...}]."""
        q = urllib.parse.urlencode({"status": "active", "site_id": self.site, "q": termo, "limit": limite})
        r = self._requisicao("GET", f"/products/search?{q}", tentativas=2)
        return [x for x in (r or {}).get("results") or [] if isinstance(x, dict) and isinstance(x.get("id"), str)]

    def nome_categoria(self, categoria_id: str) -> str | None:
        try:
            return self._requisicao("GET", f"/categories/{categoria_id}", tentativas=2).get("name")
        except ErroML:
            return None

    def reputacao(self, vendedor_id) -> str | None:
        chave = str(vendedor_id)
        if chave not in self._reputacoes:
            try:
                r = self._requisicao("GET", f"/users/{chave}", tentativas=2)
                self._reputacoes[chave] = (r.get("seller_reputation") or {}).get("level_id")
            except ErroML:
                self._reputacoes[chave] = None
        return self._reputacoes[chave]


def normalizar(bruto: dict, categoria_nome: str, reputacao: str | None) -> dict:
    """Converte o anúncio do formato da API para o formato do robô."""
    parc = bruto.get("installments") or {}
    frete = bruto.get("shipping") or {}
    foto = (bruto.get("thumbnail") or bruto.get("secure_thumbnail") or "").replace("http://", "https://")
    foto = foto.replace("-I.jpg", "-O.jpg")
    vendedor = bruto.get("seller") or {}
    rep_busca = (vendedor.get("seller_reputation") or {}).get("level_id") if isinstance(vendedor, dict) else None
    return {
        "id": bruto.get("id"),
        "titulo": bruto.get("title", ""),
        "categoria": categoria_nome,
        "preco": float(bruto.get("price") or 0),
        "preco_cheio": float(bruto["original_price"]) if bruto.get("original_price") else None,
        "condicao": bruto.get("condition"),
        "estoque": bruto.get("available_quantity", 1),
        "status": bruto.get("status", "active"),
        "vendedor_id": (vendedor.get("id") if isinstance(vendedor, dict) else None) or bruto.get("seller_id"),
        "reputacao": reputacao or rep_busca,
        "frete_gratis": bool(frete.get("free_shipping")),
        "full": frete.get("logistic_type") == "fulfillment",
        "parcelas": parc.get("quantity") or 0,
        "sem_juros": (parc.get("rate") == 0) if parc else False,
        "foto": foto,
        "permalink": bruto.get("permalink", ""),
        "catalogo": bruto.get("catalog_product_id"),
        "categoria_ml": bruto.get("category_id"),
    }


def melhor_oferta(ofertas: list[dict]) -> dict | None:
    """Entre os anúncios de um produto do catálogo, o mais barato que é novo e tem preço."""
    validas = [o for o in ofertas if o.get("item_id") and o.get("price") and o.get("condition", "new") == "new"]
    return min(validas, key=lambda o: float(o["price"]), default=None)


def normalizar_catalogo(produto: dict, oferta: dict, categoria_nome: str, reputacao: str | None) -> dict:
    """Monta a oferta a partir do produto do catálogo (nome, fotos) e de um anúncio dele (preço, vendedor, frete).
    Usado quando o Mercado Livre fecha /items para o app mas libera /products/ID/items."""
    fotos = [(f.get("secure_url") or f.get("url") or "").replace("http://", "https://")
             for f in produto.get("pictures") or [] if isinstance(f, dict)]
    fotos = [f for f in fotos if f]
    frete = oferta.get("shipping") or {}
    parc = oferta.get("installments") or {}
    pid, iid = produto.get("id") or "", oferta.get("item_id") or ""
    base = produto.get("permalink") or f"https://www.mercadolivre.com.br/p/{pid}"
    permalink = f"{base.split('?')[0]}?{urllib.parse.urlencode({'pdp_filters': f'item_id:{iid}'})}"
    marca = next((a.get("value_name") for a in produto.get("attributes") or []
                  if isinstance(a, dict) and a.get("id") == "BRAND"), None)
    return {
        "id": iid,
        "titulo": produto.get("name", ""),
        "categoria": categoria_nome,
        "preco": float(oferta.get("price") or 0),
        "preco_cheio": float(oferta["original_price"]) if oferta.get("original_price") else None,
        "condicao": oferta.get("condition", "new"),
        "estoque": oferta.get("available_quantity", 1),
        "status": "active",
        "vendedor_id": oferta.get("seller_id"),
        "reputacao": reputacao or ("ml_loja_oficial" if oferta.get("official_store_id") else None),
        "frete_gratis": bool(frete.get("free_shipping")),
        "full": frete.get("logistic_type") == "fulfillment",
        "parcelas": parc.get("quantity") or 0,
        "sem_juros": (parc.get("rate") == 0) if parc else False,
        "foto": fotos[0] if fotos else "",
        "fotos": fotos[:4],
        "marca": marca,
        "permalink": permalink,
        "catalogo": pid,
        "categoria_ml": oferta.get("category_id") or produto.get("category_id"),
    }
