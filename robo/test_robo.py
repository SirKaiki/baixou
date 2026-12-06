"""Testes do guardião e do robô (rode com: python -m unittest discover robo)."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))
import guardiao as g  # noqa: E402
import robo  # noqa: E402

REGRAS = json.loads((Path(__file__).parent.parent / "config.json").read_text())["guardiao"]
AGORA = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)
LINK_OK = "https://produto.mercadolivre.com.br/MLB-123-fone?matt_word=afiliado&matt_tool=999"


def item(**mudancas):
    base = {"id": "MLB1", "titulo": "Fone JBL Tune 520BT", "categoria": "Eletrônicos", "preco": 229.0,
            "preco_cheio": 399.0, "condicao": "new", "estoque": 10, "status": "active",
            "reputacao": "5_green", "link": LINK_OK}
    return base | mudancas


def avaliar(it, hist=None, comissao=5):
    return g.avaliar(it, REGRAS, comissao, hist or [], exige_afiliado=True)


class TestGuardiao(unittest.TestCase):
    def test_oferta_boa_passa(self):
        self.assertEqual(avaliar(item()), ("aprovada", ""))

    def test_regras_basicas(self):
        self.assertEqual(avaliar(item(condicao="used"))[0], "reprovada")
        self.assertEqual(avaliar(item(estoque=0))[1], "sem estoque")
        self.assertEqual(avaliar(item(status="paused"))[1], "anúncio inativo")
        self.assertEqual(avaliar(item(reputacao="2_orange"))[1], "vendedor com reputação baixa")
        self.assertEqual(avaliar(item(preco=390.0))[1], "desconto menor que 15%")
        self.assertEqual(avaliar(item(), comissao=0)[1], "categoria sem comissão")
        self.assertIn("palavra bloqueada", avaliar(item(titulo="Fone Réplica Premium"))[1])

    def test_desconto_absurdo_vai_para_quarentena(self):
        self.assertEqual(avaliar(item(preco=40.0))[0], "quarentena")

    def test_links(self):
        self.assertEqual(avaliar(item(link="https://produto.mercadolivre.com.br/MLB-1"))[1], "link sem código de afiliado")
        self.assertEqual(avaliar(item(link="https://lista.mercadolivre.com.br/fone?matt_word=a&matt_tool=b"))[0], "quarentena")
        self.assertEqual(avaliar(item(link="https://golpe.com/MLB-1?matt_word=a&matt_tool=b"))[1], "link fora do Mercado Livre")

    def test_links_disfarcados_sao_barrados(self):
        ok = "matt_word=a&matt_tool=b"
        for ruim in (f"https://mercadolivre.com.br@golpe.com/MLB-1?{ok}",
                     f"https://produto.mercadolivre.com.br:8443/MLB-1?{ok}",
                     f"https://golpe.com/https://produto.mercadolivre.com.br/MLB-1?{ok}",
                     f"https://produto.mercadolivre.com.br.golpe.com/MLB-1?{ok}",
                     f"https://golpe.com\\@produto.mercadolivre.com.br/MLB-1?{ok}",
                     f"http://produto.mercadolivre.com.br/MLB-1?{ok}",
                     f"https://produto.mercadolivre.com.br:abc/MLB-1?{ok}"):
            self.assertEqual(avaliar(item(link=ruim))[1], "link fora do Mercado Livre", ruim)
        self.assertEqual(avaliar(item(link=f"https://produto.mercadolivre.com.br/MLB-1?{ok}"))[0], "aprovada")

    def test_id_que_vira_nome_de_arquivo_precisa_ser_simples(self):
        for ruim in ("../../x", "a/b", "MLB 1", "", "a" * 41, None, 123):
            self.assertEqual(avaliar(item(id=ruim))[1], "código do anúncio inválido", repr(ruim))
        self.assertTrue(g.id_seguro("MLB123456") and g.id_seguro("DEMO0001"))

    def test_link_afiliado_preserva_e_substitui(self):
        url = g.link_afiliado("https://produto.mercadolivre.com.br/MLB-1-x?matt_word=velho&foo=1", "afiliado", "999")
        self.assertIn("foo=1", url)
        self.assertIn("matt_word=afiliado", url)
        self.assertNotIn("velho", url)
        self.assertIsNone(g.checar_link(url, True))

    def test_preco_cheio_inflado(self):
        hist = {"MLB1": []}
        for d in range(5):
            g.registrar_preco(hist, "MLB1", 300.0 + d, AGORA - timedelta(days=5 - d), 30)
        # sempre custou ~300, agora "de 599 por 229": cheio inflado
        self.assertEqual(avaliar(item(preco_cheio=599.0), hist["MLB1"])[1], "preço cheio inflado (acima do maior preço visto no período)")

    def test_preco_de_sempre_nao_e_promocao(self):
        hist = {"MLB1": []}
        for d in range(10):
            g.registrar_preco(hist, "MLB1", 229.0, AGORA - timedelta(days=10 - d), 30)
        self.assertEqual(avaliar(item(preco_cheio=260.0), hist["MLB1"])[0], "reprovada")

    def test_menor_preco_do_periodo(self):
        hist = {"X": []}
        for d, preco in enumerate([300.0, 280.0, 310.0, 250.0]):
            g.registrar_preco(hist, "X", preco, AGORA - timedelta(days=4 - d), 30)
        self.assertTrue(g.menor_preco_periodo(hist["X"], 250.0))
        self.assertFalse(g.menor_preco_periodo(hist["X"], 260.0))
        self.assertFalse(g.menor_preco_periodo(hist["X"][:2], 200.0))

    def test_precos_diarios(self):
        pts = [["2026-11-20T10:00+00:00", 300.0], ["2026-11-20T18:00+00:00", 280.0], ["2026-11-21T09:00+00:00", 290.0]]
        self.assertEqual(g.precos_diarios(pts), [["2026-11-20", 280.0], ["2026-11-21", 290.0]])

    def test_historico_descarta_pontos_antigos(self):
        hist = {"X": [["2026-01-01T00:00+00:00", 10.0]]}
        g.registrar_preco(hist, "X", 12.0, AGORA, 30)
        self.assertEqual(len(hist["X"]), 1)


class TestRelacionados(unittest.TestCase):
    def test_monta_so_com_ofertas_no_ar(self):
        export = {"visitas_24h": 9, "pares": [{"a": "A", "b": "B", "peso": 5}, {"a": "A", "b": "X", "peso": 9}, {"a": "A", "b": "C", "peso": 2}],
                  "populares": [{"produto": "X", "v": 9, "c": 9}, {"produto": "B", "v": 3, "c": 1}]}
        r = robo.montar_relacionados(export, {"A", "B", "C"})
        self.assertEqual(r["quem_viu"]["A"], ["B", "C"])
        self.assertEqual(r["populares"], [{"id": "B", "v": 3, "c": 1}])
        self.assertEqual(r["visitas_24h"], 9)


class TestSegurancaDoSite(unittest.TestCase):
    """A política de segurança (CSP) só libera os scripts inline conhecidos; se alguém mexer num deles sem atualizar o hash, o site quebra."""

    def test_csp_bate_com_os_scripts_inline(self):
        import base64
        import hashlib
        import re
        site = Path(__file__).resolve().parent.parent / "site"
        for nome in ("index", "painel", "privacidade"):
            html = (site / f"{nome}.html").read_text(encoding="utf-8")
            csp = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', html)
            self.assertIsNotNone(csp, nome)
            self.assertNotIn("unsafe-eval", csp.group(1))
            self.assertIn("object-src 'none'", csp.group(1))
            script_src = re.search(r"script-src ([^;]+)", csp.group(1)).group(1)
            self.assertNotIn("unsafe-inline", script_src)
            for corpo in re.findall(r"<script>(.*?)</script>", html, re.S):
                h = "'sha256-" + base64.b64encode(hashlib.sha256(corpo.encode()).digest()).decode() + "'"
                self.assertIn(h, script_src, f"{nome}: script inline sem hash na CSP")
            self.assertNotRegex(html, r"\son(error|click|load)=", nome)

    def test_app_sem_handlers_inline(self):
        js = (Path(__file__).resolve().parent.parent / "site" / "app.js").read_text(encoding="utf-8")
        self.assertNotRegex(js, r"\son(error|click|load|mouseover)=")


class TestTestesNaoMexemNosDadosReais(unittest.TestCase):
    def test_todos_os_arquivos_do_robo_sao_isolados(self):
        import re
        texto = Path(__file__).read_text(encoding="utf-8")
        isolados = set(re.findall(r'mock\.patch\.object\(robo, "(ARQ_\w+)"', texto))
        gravados = {n for n in dir(robo) if n.startswith("ARQ_") and n != "ARQ_CONFIG"}
        self.assertEqual(gravados - isolados, set(), "um teste gravaria nos dados reais do site")


class TestContadorNoRobo(unittest.TestCase):
    def _ler(self, url, env):
        import tempfile
        with tempfile.TemporaryDirectory() as d, mock.patch.object(robo, "ARQ_CONTADOR", Path(d) / "c.json"), \
                mock.patch.dict(os.environ, env, clear=True), mock.patch("urllib.request.OpenerDirector.open") as abrir:
            (Path(d) / "c.json").write_text(json.dumps({"url": url}))
            alertas = []
            robo.ler_contador(alertas)
            return abrir, alertas

    def test_endereco_estranho_nao_recebe_a_chave(self):
        for ruim in ("http://baixou.x.workers.dev", "https://golpe.com", "https://x.workers.dev.golpe.com",
                     "file:///etc/passwd", "https://x.workers.dev/../", "https://a@x.workers.dev"):
            abrir, alertas = self._ler(ruim, {"CONTADOR_TOKEN": "t"})
            abrir.assert_not_called()
            self.assertTrue(alertas, ruim)

    def test_endereco_certo_usa_a_chave_pronta(self):
        abrir, _ = self._ler("https://baixou-contador.exemplo.workers.dev", {"CONTADOR_TOKEN": "chave-pronta"})
        req = abrir.call_args[0][0]
        self.assertEqual(req.full_url, "https://baixou-contador.exemplo.workers.dev/export")
        self.assertEqual(req.get_header("Authorization"), "Bearer chave-pronta")

    def test_nao_segue_redirecionamento(self):
        self.assertIsNone(robo._SemRedirecionar().redirect_request(None, None, 302, "", {}, "https://golpe.com"))


class TestSemSegredosNoCodigo(unittest.TestCase):
    """O erro clássico de código feito por IA: colar a chave no código para "fazer funcionar". Aqui isso reprova o robô."""

    PADROES = [r"AKIA[0-9A-Z]{16}", r"gh[pousr]_[A-Za-z0-9]{30,}", r"github_pat_[A-Za-z0-9_]{30,}",
               r"\b[0-9]{8,10}:AA[A-Za-z0-9_-]{30,}", r"APP_USR-[0-9]{6,}-[0-9]{6}-[0-9a-f]{20,}",
               r"TG-[0-9a-f]{20,}", r"-----BEGIN [A-Z ]*PRIVATE KEY-----", r"xox[abps]-[A-Za-z0-9-]{20,}",
               r"(?i)(client_secret|api[_-]?key|bot_token|password)\s*[:=]\s*[\"'][A-Za-z0-9_\-]{16,}[\"']"]

    def test_nenhuma_chave_nos_arquivos(self):
        import re
        import subprocess
        raiz = Path(__file__).resolve().parent.parent
        try:
            arquivos = subprocess.run(["git", "ls-files"], cwd=raiz, capture_output=True, text=True, check=True).stdout.split()
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("fora de um repositório git")
        achados = []
        for nome in arquivos:
            if nome.endswith((".png", ".webp", ".jpg", ".ico")) or nome == "robo/test_robo.py":
                continue
            try:
                texto = (raiz / nome).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            achados += [f"{nome}: {p}" for p in self.PADROES if re.search(p, texto)]
        self.assertEqual(achados, [], "parece haver uma chave no código; ela deve ficar só nos Secrets do GitHub")

    def test_detector_funciona(self):
        import re
        exemplo = 'BOT_TOKEN = "' + "1234567890:AA" + "x" * 33 + '"'
        self.assertTrue(any(re.search(p, exemplo) for p in self.PADROES))


class TestFotos(unittest.TestCase):
    def test_so_fotos_do_mercado_livre(self):
        boa = "https://http2.mlstatic.com/D_NQ_NP_123-O.webp"
        self.assertEqual(g.foto_segura(boa), boa)
        for ruim in ("http://http2.mlstatic.com/a.jpg", "https://rastreador.com/pixel.png", "https://mlstatic.com.golpe.com/a.jpg",
                     "https://mlstatic.com@golpe.com/a.jpg", 'https://http2.mlstatic.com/a.jpg" onerror="x', "javascript:alert(1)", None, 5):
            self.assertEqual(g.foto_segura(ruim), "", repr(ruim))

    def test_pagina_de_compartilhamento_tem_csp_que_bate(self):
        import base64
        import hashlib
        import re
        import paginas
        o = {"id": "MLB123", "titulo": "Fone <b>x</b>", "preco": 99.9, "preco_cheio": 150, "desconto": 33, "foto": "https://rastreador.com/p.png"}
        h = paginas.pagina(o, "https://sirkaiki.github.io/baixou")
        self.assertNotIn("rastreador.com", h)
        self.assertNotIn("<b>x</b>", h)
        corpo = re.search(r"<script>(.*?)</script>", h, re.S).group(1)
        hash_ = "'sha256-" + base64.b64encode(hashlib.sha256(corpo.encode()).digest()).decode() + "'"
        self.assertIn(f"script-src {hash_};", h)


class TestEncerradas(unittest.TestCase):
    def test_guarda_as_que_sairam_e_esquece_depois_de_uma_semana(self):
        ant = {"A": {"id": "A", "titulo": "Fone", "categoria": "Eletrônicos", "preco": 99.9, "preco_cheio": 150.0, "desconto": 33, "foto": "https://x/a.jpg"},
               "B": {"id": "B", "titulo": "Mouse", "categoria": "Informática", "preco": 50.0}}
        velha = {"id": "C", "titulo": "Velha", "encerrada_em": (AGORA - timedelta(days=8)).isoformat(timespec="minutes")}
        voltou = {"id": "B", "titulo": "Mouse", "encerrada_em": (AGORA - timedelta(days=1)).isoformat(timespec="minutes")}
        r = robo.atualizar_encerradas({"ofertas": [velha, voltou]}, ant, {"B"}, {"A": ("reprovada", "sem estoque")}, {}, AGORA)
        ids = [o["id"] for o in r["ofertas"]]
        self.assertEqual(ids, ["A"])  # A saiu agora; B voltou ao ar; C passou de 7 dias
        self.assertEqual(r["ofertas"][0]["motivo"], "sem estoque")
        self.assertEqual(r["ofertas"][0]["preco"], 99.9)


class TestTelegram(unittest.TestCase):
    def setUp(self):
        import telegram
        self.t = telegram
        self.ofertas = [{"id": f"MLB{i}", "titulo": f"Produto {i}", "preco": 100.0, "preco_cheio": 150.0, "desconto": 10 + i} for i in range(8)]

    def test_primeira_vez_publica_so_as_3_melhores(self):
        esc, est = self.t.escolher(self.ofertas, {}, AGORA)
        self.assertEqual([o["id"] for o in esc], ["MLB7", "MLB6", "MLB5"])
        self.assertEqual(len(est["publicados"]), 5)  # as outras contam como vistas

    def test_nao_repete_e_respeita_limite(self):
        visto = AGORA.isoformat(timespec="minutes")
        est = {"publicados": {"MLB7": visto, "MLB6": visto}}
        esc, _ = self.t.escolher(self.ofertas, est, AGORA)
        self.assertEqual([o["id"] for o in esc], ["MLB5", "MLB4", "MLB3", "MLB2"])

    def test_texto_identifica_afiliado_e_escapa_html(self):
        msg = self.t.texto({"id": "MLB1", "titulo": "Fone <JBL>", "preco": 99.9, "preco_cheio": 150.0, "desconto": 33}, "https://x.github.io/baixou")
        self.assertIn("Fone &lt;JBL&gt;", msg)
        self.assertIn("Link de afiliado", msg)
        self.assertIn("https://x.github.io/baixou/o/MLB1.html", msg)

    def test_links_dos_canais_validados(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(self.t, "ARQ_CANAIS", Path(d) / "canais.json"), \
                mock.patch.dict(os.environ, {"TELEGRAM_CANAL_URL": "https://t.me/baixouofertas", "WHATSAPP_CANAL_URL": "javascript:alert(1)"}):
            self.assertEqual(self.t.gravar_canais(), {"telegram": "https://t.me/baixouofertas"})


class FakeCliente:
    """Imita a API do Mercado Livre."""
    falhar_tudo = False

    def __init__(self, *a, **k):
        self.chamadas, self.erros, self.novo_refresh_token = 1, 0, None

    def autenticar(self):
        if FakeCliente.falhar_tudo:
            raise robo.ErroML("HTTP 401 em /oauth/token")

    def buscar_categoria(self, cat, paginas):
        if cat != "MLB1000":
            return []
        return [{"id": f"MLB{n}", "title": f"Caixa de som modelo {n}", "price": 100.0, "original_price": 150.0,
                 "condition": "new", "available_quantity": 5, "status": "active",
                 "seller": {"id": 7}, "shipping": {"free_shipping": True, "logistic_type": "fulfillment"},
                 "installments": {"quantity": 6, "rate": 0}, "thumbnail": "http://http2.mlstatic.com/D_1-I.jpg", "category_id": "MLB3835",
                 "permalink": f"https://produto.mercadolivre.com.br/MLB-{n}-caixa"} for n in range(30)]

    def itens(self, ids):
        return [{"id": i, "attributes": [{"id": "BRAND", "value_name": "JBL"}],
                 "pictures": [{"secure_url": f"https://http2.mlstatic.com/D_{i}_{k}-O.jpg"} for k in range(6)]} for i in ids]

    def reputacao(self, vid):
        return "5_green"

    def nome_categoria(self, cid):
        return "Caixas de som" if cid == "MLB3835" else None

    def subcategorias(self, cid):
        return []


class BaseRoboML(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        raiz = Path(self.tmp.name)
        self.patches = [
            mock.patch.object(robo, "ARQ_HIST", raiz / "historico.json"),
            mock.patch.object(robo, "ARQ_OFERTAS", raiz / "ofertas.json"),
            mock.patch.object(robo, "ARQ_STATUS", raiz / "status.json"),
            mock.patch.object(robo, "ARQ_PRECOS", raiz / "precos.json"),
            mock.patch.object(robo, "ARQ_CATS", raiz / "categorias.json"),
            mock.patch.object(robo, "ARQ_ENCERRADAS", raiz / "encerradas.json"),
            mock.patch.object(robo, "ARQ_RELACIONADOS", raiz / "relacionados.json"),
            mock.patch.object(robo, "ARQ_CONTADOR", raiz / "contador.json"),
            mock.patch.object(robo, "ARQ_APRENDIZ", raiz / "aprendiz.json"),
            mock.patch.object(robo, "ARQ_MV", raiz / "mais_vendidos.json"),
            mock.patch.object(robo, "ARQ_PRODUTOS_ML", raiz / "produtos_ml.json"),
            mock.patch.object(robo, "ClienteML", FakeCliente),
            mock.patch.dict(os.environ, {"ML_CLIENT_ID": "x", "ML_CLIENT_SECRET": "y",
                                         "ML_MATT_WORD": "afiliado", "ML_MATT_TOOL": "999"}),
        ]
        for p in self.patches:
            p.start()
        FakeCliente.falhar_tudo = False
        self.raiz = raiz

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def ler(self, nome):
        return json.loads((self.raiz / nome).read_text())


class TestRoboReal(BaseRoboML):
    def test_publica_com_link_de_afiliado_e_foto_https(self):
        self.assertEqual(robo.main(), 0)
        ofertas = self.ler("ofertas.json")["ofertas"]
        self.assertEqual(len(ofertas), 30)
        self.assertTrue(all("matt_word=afiliado" in o["link"] and o["foto"].startswith("https://") for o in ofertas))
        self.assertTrue(ofertas[0]["full"] and ofertas[0]["frete_gratis"])
        self.assertEqual(len(ofertas[0]["fotos"]), 4)
        self.assertEqual(ofertas[0]["marca"], "JBL")
        self.assertEqual(ofertas[0]["subcategoria"], "Caixas de som")
        precos = self.ler("precos.json")
        self.assertEqual(set(precos), {o["id"] for o in ofertas})

    def test_sem_codigo_de_afiliado_nada_e_publicado(self):
        with mock.patch.dict(os.environ, {"ML_MATT_WORD": ""}):
            robo.main()
        self.assertEqual(self.ler("ofertas.json")["ofertas"], [])
        self.assertTrue(any("afiliado" in a for a in self.ler("status.json")["alertas"]))

    def test_freio_mantem_ofertas_anteriores(self):
        robo.main()
        antes = self.ler("ofertas.json")
        FakeCliente.falhar_tudo = True
        self.assertEqual(robo.main(), 2)
        self.assertEqual(self.ler("ofertas.json"), antes)
        status = self.ler("status.json")
        self.assertTrue(status["freio"])
        self.assertTrue(status["alertas"][0].startswith("FREIO ACIONADO"))


def anuncio(n, preco=100.0, cheio=150.0):
    return {"id": f"MLB{n}", "title": f"Caixa de som modelo {n}", "price": preco, "original_price": cheio,
            "condition": "new", "available_quantity": 5, "status": "active", "seller_id": 7,
            "shipping": {"free_shipping": True}, "installments": {"quantity": 6, "rate": 0},
            "thumbnail": "https://http2.mlstatic.com/D_1-I.jpg", "category_id": "MLB3835",
            "permalink": f"https://produto.mercadolivre.com.br/MLB-{n}-caixa",
            "attributes": [], "pictures": []}


class FakeClienteSemBusca(FakeCliente):
    """Como a conta real: a busca dá 403; os mais vendidos vêm como anúncio (ITEM) e como produto do catálogo."""
    precos_liberados = True

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.bloqueios, self.consultas_produto = 0, 0

    def buscar_categoria(self, cat, paginas):
        self.bloqueios += 1
        raise robo.ErroBloqueio("HTTP 403 forbidden em /sites/MLB/search")

    def mais_vendidos(self, cat):
        if cat != "MLB1000":
            return []
        return [{"id": f"MLB{n}", "type": "ITEM"} for n in range(10)] + \
               [{"id": f"MLB9{n}00", "type": "PRODUCT"} for n in range(10)] + [{"id": "MLBU1", "type": "USER_PRODUCT"}]

    def produto(self, pid):
        self.consultas_produto += 1
        return {"id": pid, "buy_box_winner": {"item_id": pid.replace("00", "01")} if FakeClienteSemBusca.precos_liberados else None}

    def ofertas_produto(self, pid):
        self.bloqueios += 1
        raise robo.ErroBloqueio("HTTP 403 PA_UNAUTHORIZED_RESULT_FROM_POLICIES em /products/ID/items")

    def itens(self, ids):
        if not FakeClienteSemBusca.precos_liberados:
            raise robo.ErroBloqueio("HTTP 403 em /items/bulk")
        return [anuncio(i[3:]) for i in ids]


class TestRoboSemBusca(BaseRoboML):
    def setUp(self):
        super().setUp()
        FakeClienteSemBusca.precos_liberados = True
        self.p = mock.patch.object(robo, "ClienteML", FakeClienteSemBusca)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        super().tearDown()

    def test_busca_fechada_garimpa_pelos_mais_vendidos(self):
        self.assertEqual(robo.main(), 0)
        ofertas = self.ler("ofertas.json")["ofertas"]
        ids = {o["id"] for o in ofertas}
        self.assertEqual(len(ofertas), 20)  # 10 anúncios + 10 produtos do catálogo (pelo buy box)
        self.assertIn("MLB9101", ids)
        self.assertTrue(all("matt_word=afiliado" in o["link"] for o in ofertas))
        status = self.ler("status.json")
        self.assertFalse(status["freio"])
        self.assertTrue(any("mais vendidos" in a for a in status["alertas"]))

    def test_sem_preco_liberado_segura_o_site_sem_freio(self):
        # Situação de hoje: o site ainda mostra a demonstração e o Mercado Livre não libera preço nenhum.
        antes = {"gerado_em": "2026-12-05T21:33+00:00", "modo": "demonstração", "ofertas": [{"id": "DEMO1", "titulo": "Exemplo"}]}
        (self.raiz / "ofertas.json").write_text(json.dumps(antes))
        FakeClienteSemBusca.precos_liberados = False
        self.assertEqual(robo.main(), 0)
        self.assertEqual(self.ler("ofertas.json"), antes)
        status = self.ler("status.json")
        self.assertFalse(status["freio"])
        self.assertTrue(status["alertas"][0].startswith("Nenhuma loja entregou produtos"))
        self.assertEqual(status["contagem"]["publicadas"], len(antes["ofertas"]))

    def test_desiste_do_catalogo_quando_nada_tem_preco(self):
        FakeClienteSemBusca.precos_liberados = False
        cliente = FakeClienteSemBusca()
        estado = {"produtos": True, "ofertas_produto": True, "tentativas": 0, "achados": 0}
        alertas = []
        ids, prontos = robo.anuncios_mais_vendidos(cliente, {"id": "MLB1000", "nome": "Som"}, estado, alertas)
        self.assertEqual((len(ids), prontos), (10, []))  # só os que já são anúncio
        self.assertEqual(cliente.consultas_produto, 5)  # desistiu depois de 5 produtos sem anúncio
        self.assertEqual(cliente.bloqueios, 1)  # a consulta bloqueada não foi repetida


class FakeClienteCatalogo(FakeClienteSemBusca):
    """Como o app com a permissão funcional certa: /items fechado, mas /products/ID/items traz os preços."""

    def produto(self, pid):
        self.consultas_produto += 1
        return {"id": pid, "name": f"Fone modelo {pid}", "permalink": f"https://www.mercadolivre.com.br/fone/p/{pid}",
                "pictures": [{"url": f"http://http2.mlstatic.com/D_{pid}_{k}-O.jpg"} for k in range(5)],
                "attributes": [{"id": "BRAND", "value_name": "JBL"}]}

    def ofertas_produto(self, pid):
        n = pid[3:]
        return [{"item_id": f"MLB{n}7", "price": 120.0, "original_price": 200.0, "condition": "new", "seller_id": 9,
                 "shipping": {"free_shipping": True, "logistic_type": "fulfillment"}, "category_id": "MLB3835"},
                {"item_id": f"MLB{n}8", "price": 99.0, "original_price": 199.0, "condition": "used", "seller_id": 9},
                {"item_id": f"MLB{n}9", "price": 130.0, "original_price": 200.0, "condition": "new", "seller_id": 9}]

    def itens(self, ids):
        if ids:
            raise robo.ErroBloqueio("HTTP 403 access_denied em /items/bulk")
        return []


class TestRoboCatalogo(BaseRoboML):
    def setUp(self):
        super().setUp()
        self.p = mock.patch.object(robo, "ClienteML", FakeClienteCatalogo)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        super().tearDown()

    def test_oferta_montada_pelo_catalogo_com_link_de_afiliado(self):
        self.assertEqual(robo.main(), 0)
        ofertas = {o["id"]: o for o in self.ler("ofertas.json")["ofertas"]}
        o = ofertas["MLB91007"]  # o mais barato NOVO (o usado de 99 fica de fora)
        self.assertEqual((o["preco"], o["preco_cheio"], o["desconto"]), (120.0, 200.0, 40))
        self.assertTrue(o["link"].startswith("https://www.mercadolivre.com.br/fone/p/MLB9100?pdp_filters=item_id"))
        self.assertIn("matt_word=afiliado", o["link"])
        self.assertTrue(o["foto"].startswith("https://") and len(o["fotos"]) == 4)
        self.assertEqual(o["marca"], "JBL")
        self.assertFalse(self.ler("status.json")["freio"])


import mais_vendidos as mvmod  # noqa: E402


class FakeVitrine:
    """Rankings com repetições: o mesmo produto na categoria e na subcategoria, e dois cadastros com o mesmo nome."""
    def __init__(self):
        self.consultas = 0

    def mais_vendidos(self, cat):
        listas = {
            "MLB1246": ["MLB100", "MLB101", "MLB102", "MLB103", "MLB104", "MLB105"],
            "MLB1271": ["MLB101", "MLB106", "MLB107"],  # Perfumes: o 101 repete
        }
        return [{"id": i, "type": "PRODUCT"} for i in listas.get(cat, [])] + [{"id": "MLBU9", "type": "USER_PRODUCT"}]

    def subcategorias(self, cid):
        return [{"id": "MLB1271", "name": "Perfumes", "total_items_in_this_category": 900}] if cid == "MLB1246" else []

    def produto(self, pid):
        self.consultas += 1
        nomes = {"MLB100": "Perfume Malbec 100 ml", "MLB101": "Batom Matte Vermelho", "MLB102": "Perfume  MALBEC 100ml",
                 "MLB103": "Perfume Malbec 100 ml", "MLB104": "Kit réplica importada", "MLB105": "Creme sem foto",
                 "MLB106": "Perfume Malbec 50 ml", "MLB107": "Hidratante inativo"}
        return {"id": pid, "name": nomes[pid], "status": "inactive" if pid == "MLB107" else "active",
                "permalink": f"https://www.mercadolivre.com.br/produto/p/{pid}",
                "pictures": [] if pid == "MLB105" else [{"url": f"http://http2.mlstatic.com/D_{pid}-O.jpg"}],
                "attributes": [{"id": "BRAND", "name": "Marca", "value_name": "O Boticário"},
                               {"id": "VOLUME", "name": "Volume", "value_name": "50 mL" if pid == "MLB106" else "100 mL"}]}


class TestMaisVendidos(unittest.TestCase):
    CFG = {"guardiao": REGRAS, "categorias": [{"id": "MLB1246", "nome": "Beleza"}]}

    def test_caracteristicas_que_viram_filtro(self):
        bruto = {"attributes": [
            {"id": "BRAND", "name": "Marca", "value_name": "Sony"},           # já tem filtro próprio
            {"id": "MODEL", "name": "Modelo", "value_name": "CFI-2014"},      # único por produto
            {"id": "GTIN", "name": "Código universal", "value_name": "7891234567890"},
            {"id": "COLOR", "name": "Cor", "value_name": " Branco  "},
            {"id": "INTERNAL_MEMORY", "name": "Memória interna", "value_name": "1 TB"},
            {"id": "IS_KIT", "name": "É kit", "value_name": "Não"},
            {"id": "WITH_BLUETOOTH", "name": "Com Bluetooth", "value_name": "Sim"},
            {"id": "LINE", "name": "Linha", "value_name": "x" * 40},          # longo demais
            {"id": "X", "name": "Cor", "value_name": "Preto"},                # repetido: fica o primeiro
            {"id": "SERIAL", "name": "Série", "value_name": "1234-5678-90"},  # parece código
            {"id": "VOLTAGE", "name": "Voltagem", "value_name": None},
            "lixo",
        ]}
        self.assertEqual(mvmod._atributos(bruto), {"Cor": "Branco", "Memória interna": "1 TB"})
        muitos = {"attributes": [{"id": f"A{i}", "name": f"Atributo {i}", "value_name": "v"} for i in range(40)]}
        self.assertEqual(len(mvmod._atributos(muitos)), mvmod.MAX_ATRIBUTOS)

    def test_vitrine_leva_as_caracteristicas_e_renova_cache_antigo(self):
        c = FakeVitrine()
        antigo = {"em": AGORA.isoformat(timespec="minutes"), "nome": "Perfume Malbec 100 ml", "foto": "https://http2.mlstatic.com/a.jpg",
                  "marca": "O Boticário", "permalink": "https://www.mercadolivre.com.br/p/MLB100", "ativo": True}
        cache = {"MLB100": dict(antigo)}  # guardado antes dos filtros: sem "atributos"
        mv = mvmod.coletar(c, self.CFG, cache, AGORA, [], "afiliado", "999")
        itens = {i["id"]: i for i in mv["categorias"][0]["itens"]}
        self.assertEqual(itens["MLB100"]["atr"], {"Volume": "100 mL"})
        self.assertEqual(itens["MLB106"]["atr"], {"Volume": "50 mL"})
        self.assertIn("atributos", cache["MLB100"])
        antes = c.consultas
        mvmod.coletar(c, self.CFG, cache, AGORA, [], "afiliado", "999")
        self.assertEqual(c.consultas, antes)  # agora vem do cache

    def test_vitrine_sem_duplicatas_e_com_link_de_afiliado(self):
        c, cache = FakeVitrine(), {}
        mv = mvmod.coletar(c, self.CFG, cache, AGORA, [], "afiliado", "999")
        itens = mv["categorias"][0]["itens"]
        nomes = [i["titulo"] for i in itens]
        # 100 e 103 têm o mesmo nome; 102 só muda espaço e maiúsculas: fica um "Malbec 100 ml". O de 50 ml fica.
        self.assertEqual(nomes, ["Perfume Malbec 100 ml", "Batom Matte Vermelho", "Perfume Malbec 50 ml"])
        # o 101 entra uma vez só, pela melhor posição: nº 1 em Perfumes (e não nº 2 em Beleza)
        self.assertEqual([(i["sub"], i["pos"]) for i in itens], [(None, 1), ("Perfumes", 1), ("Perfumes", 2)])
        for i in itens:
            self.assertIsNone(g.checar_link(i["link"], exige_afiliado=True))
            self.assertIn("matt_word=afiliado", i["link"])
            self.assertTrue(i["foto"].startswith("https://"))
        self.assertNotIn("preco", itens[0])  # sem preço: nada de inventar

    def test_guarda_os_produtos_e_nao_consulta_de_novo(self):
        c, cache = FakeVitrine(), {}
        mvmod.coletar(c, self.CFG, cache, AGORA, [], "afiliado", "999")
        antes = c.consultas
        mvmod.coletar(c, self.CFG, cache, AGORA + timedelta(hours=7), [], "afiliado", "999")
        self.assertEqual(c.consultas, antes)

    def test_sem_codigo_de_afiliado_nao_monta_vitrine(self):
        mv = mvmod.coletar(FakeVitrine(), self.CFG, {}, AGORA, [], None, None)
        self.assertEqual(mv["categorias"], [])

    def test_atualiza_no_maximo_a_cada_6_horas(self):
        feito = {"gerado_em": AGORA.isoformat()}
        self.assertFalse(mvmod.precisa_atualizar(feito, AGORA + timedelta(hours=5)))
        self.assertTrue(mvmod.precisa_atualizar(feito, AGORA + timedelta(hours=6)))
        self.assertTrue(mvmod.precisa_atualizar(feito | {"parcial": True}, AGORA + timedelta(hours=1)))
        self.assertTrue(mvmod.precisa_atualizar({}, AGORA))


class FakeClienteVitrine(FakeClienteSemBusca, FakeVitrine):
    """Como a conta real hoje: sem busca e sem preço, mas com ranking e dados do catálogo."""
    def __init__(self, *a, **k):
        FakeClienteSemBusca.__init__(self, *a, **k)
        FakeVitrine.__init__(self)

    mais_vendidos = FakeVitrine.mais_vendidos
    subcategorias = FakeVitrine.subcategorias
    produto = FakeVitrine.produto


class TestRoboVitrine(BaseRoboML):
    def setUp(self):
        super().setUp()
        FakeClienteSemBusca.precos_liberados = False
        self.p = mock.patch.object(robo, "ClienteML", FakeClienteVitrine)
        self.p.start()
        self.cfg = mock.patch.object(robo, "ler", side_effect=self._ler)
        self.cfg.start()

    def _ler(self, caminho, padrao):
        if caminho == robo.ARQ_CONFIG:
            c = json.loads(caminho.read_text(encoding="utf-8"))
            c["categorias"] = [{"id": "MLB1246", "nome": "Beleza", "comissao": 16}]
            return c
        try:
            return json.loads(Path(caminho).read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return padrao

    def tearDown(self):
        self.cfg.stop()
        self.p.stop()
        super().tearDown()

    def test_demonstracao_sai_e_entra_a_vitrine_real(self):
        demo_antes = {"gerado_em": "2026-12-05T21:33+00:00", "modo": "demonstração", "ofertas": [{"id": "DEMO1", "titulo": "Exemplo"}]}
        (self.raiz / "ofertas.json").write_text(json.dumps(demo_antes))
        self.assertEqual(robo.main(), 0)
        ofertas = self.ler("ofertas.json")
        self.assertEqual((ofertas["modo"], ofertas["ofertas"]), ("real", []))  # nada de produto simulado no ar
        mv = self.ler("mais_vendidos.json")
        self.assertEqual(len(mv["categorias"][0]["itens"]), 3)
        status = self.ler("status.json")
        self.assertFalse(status["freio"])
        self.assertEqual(status["mais_vendidos"]["produtos"], 3)


class TestClienteML(unittest.TestCase):
    def test_403_e_bloqueio_e_nao_conta_como_erro(self):
        import io
        import urllib.error
        from ml import ClienteML, ErroBloqueio
        c = ClienteML("x", "y")
        erro = urllib.error.HTTPError("https://api.mercadolibre.com/sites/MLB/search", 403, "forbidden", {},
                                      io.BytesIO(b'{"code":"forbidden"}'))
        with mock.patch("urllib.request.urlopen", side_effect=erro):
            with self.assertRaises(ErroBloqueio):
                c._requisicao("GET", "/sites/MLB/search?category=MLB1")
        self.assertEqual((c.bloqueios, c.erros), (1, 0))


# ---------------------------------------------------------------- Shopee

import shopee as sp  # noqa: E402


def no_shopee(n, desconto=40, tipo=(1,), preco="59.90"):
    return {"itemId": 22000000000 + n, "productName": f"Fone Bluetooth modelo {n}", "priceMin": preco, "priceMax": preco,
            "priceDiscountRate": desconto, "commissionRate": "0.08", "shopType": list(tipo), "ratingStar": "4.8", "sales": 900,
            "imageUrl": f"https://down-br.img.susercontent.com/file/br-{n}", "productLink": f"https://shopee.com.br/product/1/{22000000000 + n}",
            "offerLink": f"https://s.shopee.com.br/Ab{n}Cd", "shopName": "Loja X", "shopId": 1}


class TestShopeeCliente(unittest.TestCase):
    def _resposta(self, corpo):
        r = mock.MagicMock()
        r.__enter__.return_value.read.return_value = json.dumps(corpo).encode()
        return r

    def test_assinatura_bate_com_o_corpo_enviado(self):
        c = sp.ClienteShopee("123", "segredo")
        with mock.patch("urllib.request.urlopen", return_value=self._resposta({"data": {"productOfferV2": {"nodes": [no_shopee(1)], "pageInfo": {"hasNextPage": False}}}})) as abrir:
            itens = c.buscar("fone", 3)
        self.assertEqual(len(itens), 1)
        req = abrir.call_args[0][0]
        cab = req.get_header("Authorization")
        import re
        m = re.fullmatch(r"SHA256 Credential=123, Timestamp=(\d+), Signature=([0-9a-f]{64})", cab)
        self.assertIsNotNone(m, cab)
        import hashlib
        esperado = hashlib.sha256(b"123" + m.group(1).encode() + req.data + b"segredo").hexdigest()
        self.assertEqual(m.group(2), esperado)
        self.assertEqual(req.full_url, "https://open-api.affiliate.shopee.com.br/graphql")

    def test_erro_de_assinatura_vira_mensagem_clara(self):
        c = sp.ClienteShopee("123", "errado")
        with mock.patch("urllib.request.urlopen", return_value=self._resposta({"errors": [{"extensions": {"code": 10020}}]})):
            with self.assertRaises(sp.ErroShopee) as ctx:
                c.buscar("fone", 1)
        self.assertIn("SHOPEE_APP_SECRET", str(ctx.exception))

    def test_consulta_de_um_item_so_aceita_numero(self):
        c = sp.ClienteShopee("1", "2")
        self.assertIsNone(c.item("1){nodes"))
        self.assertIsNone(c.item(-5))


class TestShopeeDados(unittest.TestCase):
    def test_normalizar(self):
        i = sp.normalizar(no_shopee(7), "Eletrônicos")
        self.assertEqual(i["id"], "SHP22000000007")
        self.assertEqual(i["preco"], 59.9)
        self.assertAlmostEqual(i["preco_cheio"], 99.83, places=2)
        self.assertEqual(g.desconto(i["preco"], i["preco_cheio"]), 40)
        self.assertEqual((i["comissao"], i["loja"], i["reputacao"]), (8.0, "Shopee", "shopee_oficial"))
        self.assertEqual(i["link"], "https://s.shopee.com.br/Ab7Cd")

    def test_reputacao_por_tipo_de_loja_e_nota(self):
        self.assertEqual(sp.reputacao({"shopType": [2]}), "shopee_indicada")
        self.assertEqual(sp.reputacao({"shopType": [], "ratingStar": "4.9", "sales": 500}), "shopee_bem_avaliada")
        self.assertIsNone(sp.reputacao({"shopType": [], "ratingStar": "4.9", "sales": 3}))

    def test_id_estranho_nao_vira_oferta(self):
        self.assertEqual(sp.normalizar(no_shopee(1) | {"itemId": "../x"}, "x")["id"], "")

    def test_links_e_fotos_da_shopee(self):
        self.assertIsNone(g.checar_link("https://s.shopee.com.br/Ab1Cd", True, "Shopee"))
        for ruim in ("https://shopee.com.br.golpe.com/x", "https://golpe.com@s.shopee.com.br/x", "http://s.shopee.com.br/x",
                     "https://produto.mercadolivre.com.br/MLB-1", "https://s.shopee.com.br/"):
            self.assertIsNotNone(g.checar_link(ruim, True, "Shopee"), ruim)
        self.assertIsNotNone(g.checar_link("https://s.shopee.com.br/Ab1Cd", True, "Mercado Livre"))
        self.assertTrue(g.foto_segura("https://down-br.img.susercontent.com/file/br-1"))
        self.assertEqual(g.foto_segura("https://susercontent.com.golpe.com/x.png"), "")

    def test_guardiao_aprova_oferta_boa_da_shopee(self):
        regras = json.loads((Path(__file__).resolve().parent.parent / "config.json").read_text())["guardiao"]
        self.assertEqual(g.avaliar(sp.normalizar(no_shopee(1), "Eletrônicos"), regras, 0, [], True)[0], "aprovada")
        sem_link = sp.normalizar(no_shopee(1) | {"offerLink": ""}, "Eletrônicos")
        self.assertEqual(g.avaliar(sem_link, regras, 0, [], True), ("quarentena", "link sem código de afiliado"))
        fraca = sp.normalizar(no_shopee(1, tipo=()) | {"sales": 2}, "Eletrônicos")
        self.assertEqual(g.avaliar(fraca, regras, 0, [], True)[0], "reprovada")


class FakeShopee:
    """Imita a API de afiliados da Shopee."""
    falhar_tudo = False
    vazia = False

    def __init__(self, *a, **k):
        self.chamadas, self.erros = 0, 0

    def buscar(self, palavra, paginas, limite=50):
        self.chamadas += 1
        if FakeShopee.falhar_tudo:
            self.erros += 1
            raise sp.ErroShopee("assinatura inválida (confira SHOPEE_APP_ID e SHOPEE_APP_SECRET)")
        if FakeShopee.vazia or palavra != "fone bluetooth":
            return []
        return [no_shopee(n) for n in range(12)]

    def item(self, item_id):
        self.chamadas += 1
        return no_shopee(item_id - 22000000000)


class TestRoboShopee(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        raiz = Path(self.tmp.name)
        self.patches = [mock.patch.object(robo, n, raiz / f) for n, f in (
            ("ARQ_HIST", "historico.json"), ("ARQ_OFERTAS", "ofertas.json"), ("ARQ_STATUS", "status.json"),
            ("ARQ_PRECOS", "precos.json"), ("ARQ_CATS", "categorias.json"), ("ARQ_ENCERRADAS", "encerradas.json"),
            ("ARQ_RELACIONADOS", "relacionados.json"), ("ARQ_CONTADOR", "contador.json"),
            ("ARQ_APRENDIZ", "aprendiz.json"), ("ARQ_MV", "mais_vendidos.json"), ("ARQ_PRODUTOS_ML", "produtos_ml.json"))]
        self.patches += [mock.patch.object(robo.sp, "ClienteShopee", FakeShopee),
                         mock.patch.dict(os.environ, {"SHOPEE_APP_ID": "1", "SHOPEE_APP_SECRET": "2"}, clear=True)]
        for p in self.patches:
            p.start()
        FakeShopee.falhar_tudo = FakeShopee.vazia = False
        self.raiz = raiz

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def ler(self, nome):
        return json.loads((self.raiz / nome).read_text())

    def test_publica_ofertas_da_shopee(self):
        self.assertEqual(robo.main(), 0)
        ofertas = self.ler("ofertas.json")
        self.assertEqual(ofertas["modo"], "real")
        self.assertEqual(len(ofertas["ofertas"]), 12)
        o = ofertas["ofertas"][0]
        self.assertEqual((o["loja"], o["desconto"], o["categoria"]), ("Shopee", 40, "Eletrônicos"))
        self.assertTrue(o["link"].startswith("https://s.shopee.com.br/") and "susercontent.com" in o["foto"])
        status = self.ler("status.json")
        self.assertEqual(status["lojas"], ["Shopee"])
        self.assertTrue(status["afiliado_configurado"])

    def test_oferta_que_some_da_busca_e_rechecada(self):
        robo.main()
        FakeShopee.vazia = True
        robo.main()
        self.assertEqual(len(self.ler("ofertas.json")["ofertas"]), 12)

    def test_demonstracao_continua_aprovada_dias_depois(self):
        """Os exemplos têm histórico coerente: o guardião não acusa "preço cheio inflado" com o passar dos dias
        (antes, depois de dois dias de preços de exemplo guardados, 24 de 26 caíam na quarentena e o freio travava)."""
        import demo
        regras = REGRAS
        for dias in (0, 2, 5, 30):
            agora = datetime(2026, 11, 27, 4, 28, tzinfo=timezone.utc) + timedelta(days=dias)
            itens = [i for i in demo.gerar(agora) if not i["id"].startswith("DEMO09")]   # sem as armadilhas
            aprovadas = 0
            for item in itens:
                item["link"] = item["permalink"]
                hist = demo.historico(item, agora)
                self.assertTrue(all(p[1] <= item["preco_cheio"] for p in hist))
                situacao, motivo = g.avaliar(item, regras, 10, hist, exige_afiliado=False, checar_links=False)
                aprovadas += situacao == "aprovada"
            self.assertGreaterEqual(aprovadas, len(itens) - 2, f"dia {dias}")

    def test_estreia_depois_da_demonstracao_nao_trava_no_freio(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            robo.main()  # demonstração: 20+ ofertas simuladas
        self.assertGreaterEqual(len(self.ler("ofertas.json")["ofertas"]), 20)
        self.assertEqual(robo.main(), 0)  # estreia com 12 ofertas reais: não pode acionar "queda brusca"
        ofertas = self.ler("ofertas.json")
        self.assertEqual((ofertas["modo"], len(ofertas["ofertas"])), ("real", 12))
        self.assertFalse(any(o["id"].startswith("DEMO") for o in self.ler("encerradas.json")["ofertas"]))

    def test_chave_errada_aciona_o_freio(self):
        robo.main()
        antes = self.ler("ofertas.json")
        FakeShopee.falhar_tudo = True
        self.assertEqual(robo.main(), 2)
        self.assertEqual(self.ler("ofertas.json"), antes)
        self.assertIn("Shopee", self.ler("status.json")["alertas"][0])


# ---------------------------------------------------------------- curadoria por dados

import modelo  # noqa: E402
import aprendiz  # noqa: E402

AGORA_C = datetime(2026, 11, 26, 15, 0, tzinfo=timezone.utc)


def serie(precos, agora=AGORA_C):
    return [[(agora - timedelta(days=len(precos) - i)).isoformat(timespec="minutes"), p] for i, p in enumerate(precos)]


class TestModeloEstatistico(unittest.TestCase):
    def test_o_exemplo_dos_dois_celulares(self):
        import random
        random.seed(1)
        estavel = serie([1500 + random.uniform(-20, 20) for _ in range(60)])
        oscila = serie([random.uniform(1200, 1600) for _ in range(60)])
        self.assertIn(modelo.perfil(estavel, 1300, AGORA_C)["nivel"], ("boa", "excepcional"))
        self.assertEqual(modelo.perfil(oscila, 1300, AGORA_C)["nivel"], "comum")
        p = modelo.perfil(serie([1500 + random.uniform(-40, 40) for _ in range(60)]), 1100, AGORA_C)
        self.assertEqual(p["nivel"], "excepcional")
        self.assertTrue(p["menor_da_janela"])
        self.assertRegex(modelo.explicar(p), r"^2\d% abaixo do preço típico \(R\$ 1\.?\d{3},\d\d\) · o menor preço em 60 dias")

    def test_sem_historico_suficiente(self):
        self.assertEqual(modelo.perfil(serie([100] * 3), 50, AGORA_C), {"nivel": "sem_historico", "dias": 3})

    def test_hoje_nao_conta_como_historico(self):
        h = serie([100] * 10) + [[AGORA_C.isoformat(), 10]] * 5  # vários pontos de hoje a R$ 10 não "puxam" o típico
        self.assertEqual(modelo.perfil(h, 80, AGORA_C)["mediana"], 100)

    def test_calibragem_conta_reguas_e_exemplos(self):
        itens = [({"id": f"X{n}", "titulo": "t", "preco": 100 - n}, modelo.perfil(serie([100] * 20), 100 - n, AGORA_C)) for n in range(0, 40, 5)]
        r = modelo.calibragem(itens)
        self.assertEqual(sum(r["contagem"].values()), len(itens))
        self.assertEqual([x["ofertas"] for x in r["reguas"]], sorted([x["ofertas"] for x in r["reguas"]], reverse=True))
        self.assertTrue(r["exemplos"]["excepcional"])


class TestMemoriaDePrecos(unittest.TestCase):
    def test_compacta_pontos_antigos_em_um_por_dia(self):
        hist = {}
        for h in range(0, 24 * 10, 1):  # 10 dias, preço mudando de hora em hora
            g.registrar_preco(hist, "A", 100 + (h % 7), AGORA_C - timedelta(hours=24 * 10 - h), 90)
        pts = hist["A"]
        ultima = AGORA_C - timedelta(hours=1)  # a última chamada foi 1 h antes de AGORA_C
        antigos = [p for p in pts if datetime.fromisoformat(p[0]) < ultima - timedelta(hours=48)]
        self.assertEqual(len(antigos), len({p[0][:10] for p in antigos}))  # um por dia
        self.assertTrue(all(p[1] == 100 for p in antigos))                  # o menor do dia
        self.assertLess(len(pts), 80)

    def test_poda_produtos_sumidos(self):
        hist = {"velho": serie([10] * 3, AGORA_C - timedelta(days=200)), "novo": serie([10] * 3)}
        g.podar_historico(hist, AGORA_C, 90)
        self.assertEqual(list(hist), ["novo"])

    def test_menor_30d_olha_so_30_dias(self):
        h = serie([50] + [100] * 59)  # o R$ 50 foi há 60 dias
        self.assertTrue(g.menor_preco_periodo(h, 90))


class TestAprendiz(unittest.TestCase):
    def _dados(self, sinal=True, n=800):
        import random
        random.seed(7)
        dados = []
        for i in range(n):
            queda, infl = random.uniform(-5, 40), random.uniform(0, 40)
            x = {"queda": queda, "z": queda / 5, "percentil": 0.3, "desconto_anunciado": queda + infl, "inflacao": infl,
                 "log_preco": random.uniform(1, 4), "dias": 30.0, "frete": 0.0, "shopee": 1.0, "rep_forte": 1.0, "categoria": "A", "n": i}
            y = (1 if random.random() < aprendiz._sig(0.15 * queda - 0.08 * infl - 1) else 0) if sinal else random.choice([0, 1])
            dados.append((x, y))
        return dados

    def test_aprende_sinal_real(self):
        m = aprendiz.treinar(self._dados(), "2026-11-26")
        self.assertGreater(m["auc"], 0.75)
        pesos = dict(m["importancia"])
        self.assertLess(pesos["inflacao"], 0)  # "de" inflado pesa contra
        self.assertGreater(pesos["queda"], 0)  # queda real pesa a favor

    def test_nao_inventa_sinal(self):
        self.assertLess(aprendiz.treinar(self._dados(sinal=False), "x")["auc"], 0.62)

    def test_espera_dados_e_nao_ajuda_sem_provar(self):
        m = aprendiz.treinar(self._dados()[:50], "x")
        self.assertEqual(m["estado"], "aguardando dados")
        self.assertIsNone(aprendiz.nota(m, self._dados()[0][0]))
        bom = aprendiz.treinar(self._dados(), "x")
        self.assertFalse(aprendiz.pode_ajudar(bom, {"modo": "sombra"}))
        self.assertTrue(aprendiz.pode_ajudar(bom, {"modo": "ajudar"}))
        self.assertFalse(aprendiz.pode_ajudar(bom | {"auc": 0.55}, {"modo": "ajudar"}))

    def test_rotula_pelas_idas_a_loja(self):
        base = {}
        ofertas = [{"id": f"S{n}", "preco": 50, "desconto": 20, "categoria": "A", "loja": "Shopee"} for n in range(4)]
        perfis = {o["id"]: {"nivel": "boa", "queda": 20, "z": 3, "percentil": 0.01, "dias": 30} for o in ofertas}
        pops = [{"id": "S0", "v": 100, "c": 30}, {"id": "S1", "v": 100, "c": 2}, {"id": "S2", "v": 5, "c": 5}]
        aprendiz.registrar(base, ofertas, perfis, pops, "2026-11-26")
        rot = aprendiz.rotulados(base)
        self.assertEqual(sorted(y for _, y in rot), [0, 1])  # S2 tem poucas visitas; S3 nenhuma


class TestCuradoriaNoRobo(TestRoboShopee):
    def _historico(self, tipicos: dict):
        hist = {f"SHP{22000000000 + n}": serie(preco if isinstance(preco, list) else [preco] * 30) for n, preco in tipicos.items()}
        (self.raiz / "historico.json").write_text(json.dumps(hist))

    def test_observar_nao_muda_o_que_e_publicado(self):
        self._historico({0: 100, 1: [100] * 5 + [62] * 25})
        robo.main()
        ofertas = {o["id"]: o for o in self.ler("ofertas.json")["ofertas"]}
        self.assertEqual(len(ofertas), 12)
        self.assertEqual(ofertas["SHP22000000000"]["curadoria"]["nivel"], "excepcional")  # 59,90 contra típico de 100
        self.assertEqual(ofertas["SHP22000000001"]["curadoria"]["nivel"], "comum")        # 59,90 contra típico de 62 (o "de" de 99,83 já existiu)
        self.assertEqual(ofertas["SHP22000000002"]["curadoria"]["nivel"], "sem_historico")
        status = self.ler("status.json")
        self.assertEqual(status["curadoria"]["modo"], "observar")
        self.assertEqual(status["aprendiz"]["estado"], "aguardando dados")

    def test_aplicar_publica_so_o_que_o_modelo_aprova_sem_travar_no_freio(self):
        robo.main()  # 12 ofertas no modo observar
        self._historico({0: 100, 1: [100] * 5 + [62] * 25})
        cfg = json.loads((Path(robo.__file__).resolve().parent.parent / "config.json").read_text())
        cfg["curadoria"]["modo"] = "aplicar"
        with mock.patch.object(robo, "ARQ_CONFIG", self.raiz / "config.json"):
            (self.raiz / "config.json").write_text(json.dumps(cfg))
            self.assertEqual(robo.main(), 0)  # trocar de modo não aciona "queda brusca"
        ofertas = self.ler("ofertas.json")
        self.assertEqual([o["id"] for o in ofertas["ofertas"]], ["SHP22000000000"])
        self.assertEqual(ofertas["curadoria"], "aplicar")


class TestDiagnosticoML(unittest.TestCase):
    def test_registra_o_que_funciona_sem_vazar_token(self):
        import diagnostico_ml as d
        from ml import ClienteML, ErroML

        def falso(self, metodo, caminho, dados=None, autenticar=True, tentativas=3):
            if caminho == "/oauth/token":
                return {"access_token": "TOKEN-SECRETO"}
            if caminho.startswith("/sites/MLB/search"):
                raise ErroML("HTTP 403 em /sites/MLB/search")
            if caminho.startswith("/highlights"):
                return {"content": [{"id": "MLB111", "type": "PRODUCT"}, {"id": "MLB222", "type": "ITEM"}]}
            if caminho.startswith("/products/MLB111/items"):
                return {"results": [{"item_id": "MLB333"}]}
            if caminho.startswith("/products/MLB111"):
                return {"buy_box_winner": {"item_id": "MLB333", "price": 999}}
            if caminho.startswith("/items/bulk?ids="):
                return [{"id": "MLB333", "status_code": 200, "body": {"price": 999, "original_price": 1299}}]
            if caminho.startswith("/items/"):
                return {"price": 999, "original_price": 1299, "prices": []}
            raise ErroML("HTTP 404 em x")

        with mock.patch.object(ClienteML, "_requisicao", falso):
            r = {x["teste"]: x for x in d.rodar(ClienteML("a", "b"))}
        self.assertFalse(r["busca por categoria (/sites/MLB/search)"]["ok"])
        self.assertEqual(r["busca por categoria (/sites/MLB/search)"]["erro"], "HTTP 403")
        self.assertEqual(r["mais vendidos da categoria (/highlights)"], {"teste": "mais vendidos da categoria (/highlights)", "ok": True, "quantidade": 2, "tipos": ["ITEM", "PRODUCT"]})
        self.assertTrue(r["vários itens (/items/bulk)"]["tem_preco_original"])
        self.assertNotIn("TOKEN-SECRETO", json.dumps(list(r.values())))


class TestClienteMLAtualizado(unittest.TestCase):
    def test_itens_usa_bulk_e_status_code(self):
        from ml import ClienteML
        chamados = []

        def falso(self, metodo, caminho, *a, **k):
            chamados.append(caminho)
            return [{"id": "MLB1", "status_code": 200, "body": {"id": "MLB1"}}, {"id": "MLB2", "status_code": 404, "body": {}}]
        with mock.patch.object(ClienteML, "_requisicao", falso):
            self.assertEqual(ClienteML("a", "b").itens(["MLB1", "MLB2"]), [{"id": "MLB1"}])
        self.assertTrue(chamados[0].startswith("/items/bulk?ids="))

    def test_erro_403_mostra_o_motivo_da_api(self):
        import io
        import urllib.error
        from ml import ClienteML, ErroML
        corpo = b'{"code": "PA_UNAUTHORIZED_RESULT_FROM_POLICIES", "status": 403}'
        erro = urllib.error.HTTPError("https://api.mercadolibre.com/highlights", 403, "Forbidden", {}, io.BytesIO(corpo))
        with mock.patch("urllib.request.urlopen", side_effect=erro):
            with self.assertRaises(ErroML) as ctx:
                ClienteML("a", "b")._requisicao("GET", "/highlights/MLB/category/MLB1055", tentativas=1)
        self.assertEqual(str(ctx.exception), "HTTP 403 PA_UNAUTHORIZED_RESULT_FROM_POLICIES em /highlights/MLB/category/MLB1055")


if __name__ == "__main__":
    unittest.main()


class TestTesteLoginML(unittest.TestCase):
    def test_nao_imprime_token_e_recusa_codigo_estranho(self):
        import contextlib
        import io
        import teste_usuario_ml as t

        class Falso:
            def __init__(self, *a):
                self.token = self.refresh_token = None

            def trocar_codigo(self, codigo, redirect):
                self.token, self.refresh_token = "APP_USR-segredo-token", "TG-segredo-refresh"

            def _requisicao(self, metodo, caminho, **k):
                return {"results": [], "content": [], "price": 10}

        saida = io.StringIO()
        with mock.patch.object(t, "ClienteML", Falso), contextlib.redirect_stdout(saida), \
                mock.patch.dict(os.environ, {"ML_CLIENT_ID": "x", "ML_CLIENT_SECRET": "y", "GITHUB_STEP_SUMMARY": ""}):
            with mock.patch.dict(os.environ, {"CODIGO": "TG-123; rm -rf /"}):
                self.assertEqual(t.main(), 1)
            with mock.patch.dict(os.environ, {"CODIGO": "TG-abcdef1234567890"}):
                self.assertEqual(t.main(), 0)
        self.assertNotIn("segredo", saida.getvalue())
        self.assertIn("um anúncio (/items/ID)", saida.getvalue())


import lista_completa as lc  # noqa: E402
from ml import ErroBloqueio, ErroML  # noqa: E402


class FakeArvore:
    """Árvore de categorias simulada: raiz A com as filhas B e C (C fechada para o app)."""
    def __init__(self):
        self.consultas = []

    def _c(self, nome):
        self.consultas.append(nome)

    def categorias_raiz(self):
        self._c("raiz")
        return [{"id": "MLBA1", "name": "Casa"}]

    def categoria(self, cid):
        self._c("cat " + cid)
        dados = {"MLBA1": ("Casa", [{"name": "Casa"}], ["MLBB1", "MLBC1"]),
                 "MLBB1": ("Cozinha", [{"name": "Casa"}, {"name": "Cozinha"}], []),
                 "MLBC1": ("Jardim", [{"name": "Casa"}, {"name": "Jardim"}], [])}
        nome, caminho, filhas = dados[cid]
        return {"name": nome, "path_from_root": caminho, "children_categories": [{"id": f} for f in filhas]}

    def mais_vendidos(self, cid):
        self._c("top " + cid)
        if cid == "MLBC1":
            raise ErroBloqueio("HTTP 403")
        return {"MLBA1": [{"id": "MLB1001", "type": "PRODUCT"}, {"id": "MLB1002", "type": "PRODUCT"}, {"id": "MLB9", "type": "ITEM"}],
                "MLBB1": [{"id": "MLB1002", "type": "PRODUCT"}, {"id": "MLB1003", "type": "PRODUCT"}, {"id": "MLB1004", "type": "PRODUCT"}]}[cid]

    def produto(self, pid):
        self._c("prod " + pid)
        nomes = {"MLB1001": "Panela de Pressão 4,5 L", "MLB1002": "Air Fryer Mondial 4L", "MLB1003": "Liquidificador inativo",
                 "MLB1004": "Panela de pressão 4,5L"}  # 1004: mesmo nome do 1001 escrito diferente
        return {"name": nomes[pid], "status": "inactive" if pid == "MLB1003" else "active"}

    def tendencias(self, cid=None):
        self._c("trends " + str(cid))
        return [] if cid else ["air fryer", "Air Fryer"]

    def buscar_produtos(self, termo, limite=50):
        self._c("busca " + termo)
        return [{"id": "MLB1002", "name": "Air Fryer Mondial 4L"}, {"id": "MLB2001", "name": "Air Fryer Philco 12L"}]


class TestListaCompleta(unittest.TestCase):
    def rodar(self, estado=None, fake=None, agora=AGORA):
        estado = estado or lc.estado_vazio()
        r = lc.Rodada(fake or FakeArvore(), estado, agora, tempo_max=60, pausa=0)
        r.tendencias()
        r.categorias()
        return estado, r

    def test_percorre_todas_as_categorias_e_guarda_a_melhor_posicao(self):
        e, r = self.rodar()
        p = e["produtos"]
        self.assertEqual(sorted(p), ["MLB1001", "MLB1002", "MLB1004", "MLB2001"])  # sem o ITEM e sem o inativo
        self.assertEqual(p["MLB1002"][1:4], ["Casa", "1º em Cozinha", 1])         # melhor posição vence o termo em alta
        self.assertEqual(p["MLB2001"][1:3], [lc.EM_ALTA, "em alta: air fryer"])
        self.assertEqual(e["ciclos"], 1)
        self.assertEqual(e["fila"], [])  # volta completa (a categoria fechada é pulada)
        self.assertGreater(r.novos, 0)

    def test_continua_de_onde_parou_e_nao_repete_consultas(self):
        fake = FakeArvore()
        e = lc.estado_vazio()
        r = lc.Rodada(fake, e, AGORA, tempo_max=60, pausa=0)
        limite = iter(range(5))
        r.tem_tempo = lambda: next(limite, None) is not None  # acaba o tempo no meio da varredura
        r.categorias()
        self.assertTrue(e["fila"])
        e2, _ = self.rodar(e, fake)
        self.assertEqual(sorted(e2["produtos"]), ["MLB1001", "MLB1002", "MLB1004", "MLB2001"])
        self.assertEqual(fake.consultas.count("prod MLB1001"), 1)  # o nome já guardado não é pedido de novo

    def test_tendencias_uma_vez_por_dia(self):
        fake = FakeArvore()
        e, _ = self.rodar(fake=fake)
        e["fila"] = ["MLBB1"]
        self.rodar(e, fake, AGORA + timedelta(hours=2))
        self.assertEqual(fake.consultas.count("busca air fryer"), 1)  # "Air Fryer" repetido também não

    def test_muitos_erros_param_a_rodada(self):
        class Quebrado(FakeArvore):
            def categoria(self, cid):
                raise ErroML("HTTP 500")
        e = lc.estado_vazio()
        e["fila"] = [f"MLBX{i}" for i in range(100)]
        r = lc.Rodada(Quebrado(), e, AGORA, tempo_max=60, pausa=0)
        r.categorias()
        self.assertEqual(r.erros, lc.MAX_ERROS)
        self.assertEqual(len(e["fila"]), 100 - lc.MAX_ERROS)

    def test_poda_e_texto(self):
        e, _ = self.rodar()
        e["produtos"]["MLB7777"] = ["Velho", "Casa", "1º em Casa", 1, "2020-01-01"]
        lc.podar(e, AGORA)
        self.assertNotIn("MLB7777", e["produtos"])
        mv = {"categorias": [{"nome": "Beleza", "itens": [{"id": "MLB5", "titulo": "Batom", "sub": "Maquiagem", "pos": 2,
                                                           "link": "https://www.mercadolivre.com.br/p/MLB5?matt_word=x&matt_tool=1"}]}]}
        t = lc.texto(e, mv, AGORA)
        self.assertIn("4 produtos", t)  # 1004 tem o mesmo nome do 1001: aparece uma vez
        self.assertIn("2º em Maquiagem | Batom\nhttps://www.mercadolivre.com.br/p/MLB5\n", t)
        self.assertIn("1º em Cozinha | Air Fryer Mondial 4L\nhttps://www.mercadolivre.com.br/p/MLB1002\n", t)
        self.assertNotIn("matt_", t)
        self.assertLess(t.index("== Casa"), t.index(f"== {lc.EM_ALTA}"))  # termos em alta no fim
        self.assertIn("volta 1 completa", t)
        lista = lc.montar(e, mv, AGORA)
        self.assertEqual((lista["total"], lista["volta"], lista["faltam"]), (4, 1, 0))
        self.assertEqual(lista["grupos"][0]["itens"][0], {"origem": "2º em Maquiagem", "nome": "Batom", "link": "https://www.mercadolivre.com.br/p/MLB5"})
        self.assertEqual(lc.texto(e, {}, AGORA, lista=lista), t)
        e["cats"]["MLBZ1"] = {"nome": "Beleza e Cuidado Pessoal", "raiz": "Beleza e Cuidado Pessoal", "volta": 1}
        self.assertIn("== Beleza e Cuidado Pessoal (1) ==", lc.texto(e, mv, AGORA, {"Beleza": "MLBZ1"}))  # nome do Mercado Livre

    def test_nova_volta_so_depois_de_uma_semana(self):
        fake = FakeArvore()
        e, _ = self.rodar(fake=fake)
        self.rodar(e, fake, AGORA + timedelta(days=2))
        self.assertEqual(e["ciclos"], 1)
        self.rodar(e, fake, AGORA + timedelta(days=8))
        self.assertEqual(e["ciclos"], 2)

    def test_categoria_sem_ranking_nao_conta_como_erro(self):
        class SemRanking(FakeArvore):
            def mais_vendidos(self, cid):
                raise ErroML("HTTP 404 em /highlights/MLB/category/x")
        e, r = self.rodar(fake=SemRanking())
        self.assertEqual((r.erros, e["fila"]), (0, []))


import enviar_tabela as et  # noqa: E402


class FakeGitHub(et.GitHub):
    def __init__(self, conteudo=None):
        super().__init__("tok", "dono/repo")
        self.feitas, self.conteudo = [], conteudo

    def chamar(self, metodo, caminho, dados=None):
        self.feitas.append((metodo, caminho, dados))
        if (metodo, caminho) == ("GET", ""):
            return {"default_branch": "main"}
        if caminho == "/git/ref/heads/main":
            return {"object": {"sha": "c1"}}
        if caminho == "/git/commits/c1":
            return {"tree": {"sha": "t1"}}
        if caminho == "/git/trees/t1":
            return {"tree": [{"path": "produtos.csv", "sha": "b1"}] if self.conteudo is not None else []}
        if caminho == "/git/blobs/b1":
            return {"content": base64.b64encode(self.conteudo.encode()).decode()}
        return {"sha": "novo-" + caminho.rsplit("/", 1)[-1]}


import base64  # noqa: E402


class TestEnviarTabela(unittest.TestCase):
    def lista(self, n):
        itens = [{"origem": "x", "nome": f"=Produto {i}", "link": f"https://www.mercadolivre.com.br/p/MLB{1000 + i}"} for i in range(n)]
        itens += [{"nome": "Golpe", "link": "https://evil.com/p/MLB1"}, {"nome": "Repetido", "link": itens[0]["link"]}]
        return {"grupos": [{"nome": "Casa", "itens": itens}]}

    def rodar(self, gh, lista, env=None):
        with tempfile.TemporaryDirectory() as d:
            arq = Path(d) / "lista.json"
            arq.write_text(json.dumps(lista), encoding="utf-8")
            with mock.patch.object(et, "ARQ_LISTA", arq), mock.patch.object(et, "GitHub", lambda t, r: gh), \
                 mock.patch.dict(os.environ, env if env is not None else {"TABELA_TOKEN": "tok", "TABELA_REPO": "dono/repo"}, clear=True):
                return et.main()

    def test_tabela_so_com_links_do_mercado_livre_e_sem_formulas(self):
        csv_, n = et.tabela(self.lista(3))
        self.assertEqual(n, 3)
        self.assertEqual(csv_.splitlines()[:2], ["Categoria,Produto,Link", "Casa,'=Produto 0,https://www.mercadolivre.com.br/p/MLB1000"])
        self.assertNotIn("evil", csv_)

    def test_envia_so_a_tabela_com_autor_neutro(self):
        gh = FakeGitHub(conteudo="Categoria,Produto,Link\n" + "a,b,c\n" * 150)
        self.assertEqual(self.rodar(gh, self.lista(200)), 0)
        arvore = next(d for m, c, d in gh.feitas if c == "/git/trees" and m == "POST")
        self.assertEqual([x["path"] for x in arvore["tree"]], ["produtos.csv"])  # só a tabela muda
        self.assertEqual(arvore["base_tree"], "t1")                              # os outros arquivos ficam
        commit = next(d for m, c, d in gh.feitas if c == "/git/commits")
        self.assertEqual((commit["message"], commit["author"]["name"], commit["parents"]), ("Tabela de produtos", "Tabela", []))  # sem histórico
        self.assertNotIn("baixou", json.dumps(commit).lower())
        self.assertIn(("PATCH", "/git/refs/heads/main", {"sha": "novo-commits", "force": True}), gh.feitas)

    def test_nao_sobrescreve_se_o_repositorio_mudou_no_meio(self):
        class Mudou(FakeGitHub):
            def chamar(self, metodo, caminho, dados=None):
                if caminho == "/git/ref/heads/main" and any(m == "POST" for m, _, _ in self.feitas):
                    self.feitas.append((metodo, caminho, dados))
                    return {"object": {"sha": "c2"}}  # a planilha chegou enquanto a tabela era montada
                return super().chamar(metodo, caminho, dados)
        gh = Mudou(conteudo="Categoria,Produto,Link\n" + "a,b,c\n" * 150)
        self.assertEqual(self.rodar(gh, self.lista(200)), 0)
        self.assertFalse(any(m == "PATCH" for m, _, _ in gh.feitas))

    def test_nao_envia_sem_mudanca_sem_segredos_ou_se_encolher_demais(self):
        lista = self.lista(200)
        igual = FakeGitHub(conteudo=et.tabela(lista)[0])
        self.assertEqual(self.rodar(igual, lista), 0)
        self.assertFalse(any(m == "POST" for m, _, _ in igual.feitas))
        self.assertEqual(self.rodar(FakeGitHub(), lista, env={}), 0)  # sem segredos: não faz nada
        grande = FakeGitHub(conteudo="Categoria,Produto,Link\n" + "a,b,c\n" * 1000)
        self.assertEqual(self.rodar(grande, lista), 1)
        self.assertFalse(any(m == "POST" for m, _, _ in grande.feitas))
        self.assertEqual(self.rodar(FakeGitHub(), self.lista(10)), 1)  # tabela pequena demais
        self.assertEqual(self.rodar(FakeGitHub(), lista, env={"TABELA_TOKEN": "t", "TABELA_REPO": "x; rm -rf /"}), 1)
