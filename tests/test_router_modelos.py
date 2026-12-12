"""Modelo/esforco escolhidos pelo painel (ordem.json) e a flag --modelos."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import worker_router as wr  # noqa: E402

CWD = "/tmp/projeto"


def _ordem(tmp_path, monkeypatch, dados):
    caminho = tmp_path / "ordem.json"
    caminho.write_text(json.dumps(dados), encoding="utf-8")
    monkeypatch.setenv("WORKER_ASK_ORDEM", str(caminho))
    return caminho


def _argv(name, mode="write"):
    return wr.build_argv(name, "/bin/" + name, mode, CWD)


def _valor(argv, flag):
    return argv[argv.index(flag) + 1]


def _catalogos_escolha(monkeypatch):
    monkeypatch.setattr(wr, "_catalogo_zcode", lambda: {"itens": [
        {"modelo": "glm-5.4", "esforcos": ["low", "high"]}], "erro": None})
    monkeypatch.setattr(wr, "_catalogo_muse", lambda: {"itens": [
        {"modelo": "muse-spark-1.4", "esforcos": ["medium", "high"]}], "erro": None})
    monkeypatch.setattr(wr, "_catalogo_codex", lambda: {"itens": [
        {"modelo": "gpt-6.1-terra", "esforcos": ["low", "medium", "high"]}], "erro": None})
    monkeypatch.setattr(wr, "_catalogo_claude", lambda: {"itens": [
        {"modelo": "sonnet", "esforcos": ["high"]},
        {"modelo": "opus", "esforcos": ["low", "high"]}], "erro": None})


def test_sem_arquivo_argv_identico_ao_atual(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKER_ASK_ORDEM", str(tmp_path / "nao-existe.json"))
    esperado = {
        "zcode-worker": ("--model", "glm-5.3-flash", "--effort", "high"),
        "muse-ask": ("--model", "muse-spark-1.3-contributor", "--effort", "high"),
        "opencode-ask": ("--model", "auto", "--effort", "high"),
        "claude-ask": ("--model", "haiku",),
    }
    for nome, pares in esperado.items():
        argv = _argv(nome)
        for indice in range(0, len(pares), 2):
            assert _valor(argv, pares[indice]) == pares[indice + 1]
    assert "--model" not in _argv("codex-ask")
    assert "--effort" not in _argv("claude-ask")
    assert _argv("codex-terra") == ["/bin/codex-terra", "--mode", "write", "--model",
                                    "gpt-6.1-terra", "--effort", "medium", "--cwd", CWD]
    assert _argv("zcode-pago")[1:] == _argv("zcode-worker")[1:]


def test_sem_chave_modelos_argv_identico_ao_atual(tmp_path, monkeypatch):
    _ordem(tmp_path, monkeypatch, {"provedores": ["zcode", "muse", "opencode", "codex", "claude"]})
    atual = {
        "zcode-worker": ["/bin/zcode-worker", "--mode", "edit", "--model", "glm-5.3-flash",
                         "--effort", "high", "--cwd", CWD, "--queue-timeout",
                         f"{wr._zcode_queue_timeout():g}"],
        "muse-ask": ["/bin/muse-ask", "--mode", "write", "--model", "muse-spark-1.3-contributor",
                     "--effort", "high", "--cwd", CWD],
        "opencode-ask": ["/bin/opencode-ask", "--mode", "write", "--model", "auto",
                         "--effort", "high", "--cwd", CWD],
        "codex-ask": ["/bin/codex-ask", "--mode", "write", "--cwd", CWD],
        "claude-ask": ["/bin/claude-ask", "--mode", "write", "--model", "haiku", "--cwd", CWD],
    }
    for nome, argv in atual.items():
        assert _argv(nome) == argv


def test_escolhas_validas_aplicadas(tmp_path, monkeypatch):
    _catalogos_escolha(monkeypatch)
    _ordem(tmp_path, monkeypatch, {"modelos": {
        "zcode": {"modelo": "glm-5.4", "esforco": "low"},
        "muse": {"modelo": "muse-spark-1.4", "esforco": "medium"},
        "codex": {"modelo": "gpt-6.1-terra", "esforco": "medium"},
        "claude": {"modelo": "sonnet", "esforco": "high"},
    }})
    assert _valor(_argv("zcode-worker"), "--model") == "glm-5.4"
    assert _valor(_argv("zcode-worker"), "--effort") == "low"
    assert _valor(_argv("muse-ask"), "--model") == "muse-spark-1.4"
    assert _valor(_argv("muse-ask"), "--effort") == "medium"
    assert _valor(_argv("codex-ask"), "--model") == "gpt-6.1-terra"
    assert _valor(_argv("codex-ask"), "--effort") == "medium"
    assert _valor(_argv("claude-ask"), "--model") == "sonnet"
    assert _valor(_argv("claude-ask"), "--effort") == "high"


def test_zcode_pago_nunca_usa_escolha(tmp_path, monkeypatch):
    _catalogos_escolha(monkeypatch)
    _ordem(tmp_path, monkeypatch, {"modelos": {
        "zcode": {"modelo": "glm-5.4", "esforco": "low"},
    }})
    argv = _argv("zcode-pago")
    assert _valor(argv, "--model") == "glm-5.3-flash"
    assert _valor(argv, "--effort") == "high"


@pytest.mark.parametrize("valor", [
    {"modelo": "com espaco"},
    {"modelo": "a;b"},
    {"modelo": "--x"},
    {"modelo": ""},
    {"modelo": 5},
    {"modelo": "muse-ok", "esforco": "turbo"},
    {"modelo": "muse-ok", "esforco": 3},
    "nao-dict",
    ["muse-ok"],
])
def test_entrada_invalida_ignorada_sem_afetar_validas(tmp_path, monkeypatch, valor):
    _catalogos_escolha(monkeypatch)
    _ordem(tmp_path, monkeypatch, {"modelos": {
        "zcode": {"modelo": "glm-5.4", "esforco": "low"},
        "muse": valor,
    }})
    assert _valor(_argv("zcode-worker"), "--model") == "glm-5.4"
    assert _valor(_argv("muse-ask"), "--model") == "muse-spark-1.3-contributor"
    assert _valor(_argv("muse-ask"), "--effort") == "high"


@pytest.mark.parametrize("provedor,modelo,esforco", [
    ("zcode", "glm-5.4", "medium"),
    ("codex", "gpt-6.1-terra", "max"),
    ("codex", "modelo-inexistente", "high"),
])
def test_modelo_ou_esforco_fora_do_catalogo_cai_no_padrao(
        tmp_path, monkeypatch, capsys, provedor, modelo, esforco):
    _catalogos_escolha(monkeypatch)
    _ordem(tmp_path, monkeypatch, {"modelos": {
        provedor: {"modelo": modelo, "esforco": esforco},
    }})
    assert wr._modelos_escolhidos() == {}
    assert f"escolha de {provedor}" in capsys.readouterr().err
    painel = wr._modelos_painel()
    assert painel["provedores"][provedor]["modelo"] == wr._MODELOS_PADRAO[provedor][0]
    assert painel["provedores"][provedor]["esforco"] == wr._MODELOS_PADRAO[provedor][1]


def test_provedor_desconhecido_ignorado(tmp_path, monkeypatch):
    _ordem(tmp_path, monkeypatch, {"modelos": {
        "desconhecido": {"modelo": "x", "esforco": "low"},
        "claude": {"modelo": "opus"},
    }})
    assert "desconhecido" not in wr._modelos_escolhidos()
    assert _valor(_argv("claude-ask"), "--model") == "opus"
    assert "--effort" not in _argv("claude-ask")


def test_modelos_nao_dict_vira_vazio(tmp_path, monkeypatch):
    _ordem(tmp_path, monkeypatch, {"modelos": [{"modelo": "x"}]})
    assert wr._modelos_escolhidos() == {}
    assert "--model" not in _argv("codex-ask")


def test_modelos_flag_json_sem_catalogo(tmp_path, monkeypatch, capsys):
    _catalogos_escolha(monkeypatch)
    _ordem(tmp_path, monkeypatch, {"modelos": {
        "zcode": {"modelo": "glm-5.4", "esforco": "high"},
        "muse": {"modelo": "muse-spark-1.4"},
    }})
    monkeypatch.setattr(wr, "_LOG_FD", None)
    monkeypatch.setattr(wr, "_LOG_FAILED", False)
    with pytest.raises(SystemExit) as exc:
        wr._main_impl(["--modelos"])
    assert exc.value.code == 0
    dados = json.loads(capsys.readouterr().out)
    assert dados["schema"] == 1
    assert "catalogo" not in dados
    zcode = dados["provedores"]["zcode"]
    assert zcode["modelo"] == "glm-5.4"
    assert zcode["esforco"] == "high"
    assert zcode["padrao"] == {"modelo": "glm-5.3-flash", "esforco": "high"}
    assert zcode["escolhido"] is True
    assert zcode["wrapper"] == "zcode-worker"
    assert dados["provedores"]["muse"]["modelo"] == "muse-spark-1.4"
    assert dados["provedores"]["muse"]["esforco"] == "high"
    assert dados["provedores"]["codex"]["modelo"] == "gpt-6.3-astra"
    assert dados["provedores"]["codex"]["esforco"] == "low"
    assert dados["provedores"]["codex"]["padrao"] == {
        "modelo": "gpt-6.3-astra", "esforco": "low"}
    assert dados["provedores"]["codex"]["escolhido"] is False
    assert dados["provedores"]["claude"]["modelo"] == "haiku"


def test_modelos_flag_com_catalogo(tmp_path, monkeypatch, capsys):
    _ordem(tmp_path, monkeypatch, {})
    monkeypatch.setattr(wr, "_catalogo_zcode",
                        lambda: {"itens": [{"modelo": "glm-5.4", "esforcos": ["high"], "nota": ""}],
                                 "erro": None})
    monkeypatch.setattr(wr, "_catalogo_muse", lambda: {"itens": [], "erro": "indisponivel"})
    monkeypatch.setattr(wr, "_catalogo_opencode", lambda: {"itens": [], "erro": None})
    monkeypatch.setattr(wr, "_catalogo_codex", lambda: {"itens": [], "erro": None})
    monkeypatch.setattr(wr, "_catalogo_claude", lambda: {"itens": [], "erro": None})
    monkeypatch.setattr(wr, "_LOG_FD", None)
    monkeypatch.setattr(wr, "_LOG_FAILED", False)
    with pytest.raises(SystemExit) as exc:
        wr._main_impl(["--modelos", "--catalogo"])
    assert exc.value.code == 0
    dados = json.loads(capsys.readouterr().out)
    assert dados["catalogo"]["zcode"]["itens"][0]["modelo"] == "glm-5.4"
    assert dados["catalogo"]["muse"]["erro"] == "indisponivel"
    assert set(dados["catalogo"]) == {"zcode", "muse", "opencode", "codex", "claude"}


def test_parse_catalogo_zcode_agrupa_esforcos():
    saida = "GLM-5.4 effort=max\nGLM-5.4 effort=low\nGLM-5.3 effort=high\nlixo\n"
    dados = wr._parse_catalogo_zcode(saida)
    assert dados["erro"] is None
    assert dados["itens"] == [
        {"modelo": "glm-5.4", "esforcos": ["max", "low"], "nota": ""},
        {"modelo": "glm-5.3", "esforcos": ["high"], "nota": ""},
    ]


def test_parse_catalogo_muse():
    saida = ("muse-spark-1.3 medium|high nota livre aqui\n"
             "invalido!! high x\n"
             "muse-x turbo lixo\n")
    dados = wr._parse_catalogo_muse(saida)
    assert dados["erro"] is None
    assert dados["itens"] == [
        {"modelo": "muse-spark-1.3", "esforcos": ["medium", "high"], "nota": "nota livre aqui"},
    ]


def test_parse_catalogo_opencode():
    saida = "opencode-go/gpt-6-luna    go   saida $0.5/M\nsem-barra effort=low\n"
    dados = wr._parse_catalogo_opencode(saida)
    assert dados["erro"] is None
    assert dados["itens"] == [
        {"modelo": "opencode-go/gpt-6-luna", "esforcos": [], "nota": "go saida $0.5/M"},
    ]


def test_catalogo_codex_le_arquivo(tmp_path, monkeypatch):
    caminho = tmp_path / "models_cache.json"
    caminho.write_text(json.dumps({"models": [
        {"slug": "gpt-6.1-terra", "visibility": "list", "display_name": "Terra",
         "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"},
                                         {"effort": "turbo"}, {"effort": "max"}]},
        {"slug": "oculto", "visibility": "hidden", "display_name": "X",
         "supported_reasoning_levels": [{"effort": "low"}]},
    ]}), encoding="utf-8")
    monkeypatch.setenv("WORKER_ASK_CODEX_MODELS", str(caminho))
    dados = wr._catalogo_codex()
    assert dados["erro"] is None
    assert dados["itens"] == [
        {"modelo": "gpt-6.1-terra", "esforcos": ["low", "high"], "nota": "Terra"},
    ]


def test_catalogo_codex_arquivo_ausente(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKER_ASK_CODEX_MODELS", str(tmp_path / "nao-existe.json"))
    assert wr._catalogo_codex() == {"itens": [], "erro": "indisponivel"}


class _Proc:
    def __init__(self, returncode=0, stdout=b""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = b"segredo-do-wrapper"


def _fake_run(monkeypatch, proc):
    monkeypatch.setattr(wr.shutil, "which", lambda nome: "/bin/" + nome)
    monkeypatch.setattr(wr.subprocess, "run", lambda *a, **k: proc)


def test_catalogo_zcode_via_wrapper(monkeypatch):
    _fake_run(monkeypatch, _Proc(stdout=b"GLM-5.4 effort=max\n"))
    assert wr._catalogo_zcode() == {
        "itens": [{"modelo": "glm-5.4", "esforcos": ["max"], "nota": ""}], "erro": None}


def test_catalogo_muse_via_wrapper(monkeypatch):
    _fake_run(monkeypatch, _Proc(stdout=b"muse-spark-1.3 medium|high\n"))
    assert wr._catalogo_muse() == {
        "itens": [{"modelo": "muse-spark-1.3", "esforcos": ["medium", "high"], "nota": ""}],
        "erro": None}


def test_catalogo_opencode_via_wrapper(monkeypatch):
    _fake_run(monkeypatch, _Proc(stdout=b"opencode-go/gpt-6-luna   go saida\n"))
    assert wr._catalogo_opencode() == {
        "itens": [{"modelo": "opencode-go/gpt-6-luna", "esforcos": [], "nota": "go saida"}],
        "erro": None}


@pytest.mark.parametrize("proc", [
    _Proc(returncode=1, stdout=b"GLM-5.4 effort=max\n"),
    _Proc(returncode=0, stdout=b"   \n"),
])
def test_catalogo_wrapper_falha_vira_indisponivel(monkeypatch, proc):
    _fake_run(monkeypatch, proc)
    assert wr._catalogo_zcode() == {"itens": [], "erro": "indisponivel"}
    assert wr._catalogo_muse() == {"itens": [], "erro": "indisponivel"}
    assert wr._catalogo_opencode() == {"itens": [], "erro": "indisponivel"}


def test_catalogo_wrapper_ausente_vira_indisponivel(monkeypatch):
    monkeypatch.setattr(wr.shutil, "which", lambda nome: None)
    assert wr._catalogo_zcode() == {"itens": [], "erro": "indisponivel"}


def test_catalogo_claude_fixo():
    dados = wr._catalogo_claude()
    assert dados["erro"] is None
    assert [item["modelo"] for item in dados["itens"]] == ["haiku", "sonnet", "opus", "fable"]
    assert dados["itens"][0]["esforcos"] == ["low", "medium", "high", "xhigh", "max"]


def test_catalogo_indisponivel_ignora_escolha_com_aviso(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(wr, "_catalogo_zcode", wr._catalogo_indisponivel)
    _ordem(tmp_path, monkeypatch, {"modelos": {"zcode": {"modelo": "glm-5.4", "esforco": "high"}}})
    assert wr._modelos_escolhidos() == {}
    assert "escolha de zcode" in capsys.readouterr().err
    assert _valor(_argv("zcode-worker"), "--model") == wr._MODELOS_PADRAO["zcode"][0]


def test_esforco_omitido_e_validado_pelo_efetivo(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(wr, "_catalogo_muse", lambda: {"itens": [
        {"modelo": "muse-leve", "esforcos": ["low"]}], "erro": None})
    _ordem(tmp_path, monkeypatch, {"modelos": {"muse": {"modelo": "muse-leve"}}})
    assert wr._modelos_escolhidos() == {}
    assert "escolha de muse" in capsys.readouterr().err
    assert _valor(_argv("muse-ask"), "--model") == wr._MODELOS_PADRAO["muse"][0]


def test_codex_sem_esforco_informa_o_efetivo(tmp_path, monkeypatch):
    _catalogos_escolha(monkeypatch)
    _ordem(tmp_path, monkeypatch, {"modelos": {"codex": {"modelo": "gpt-6.1-terra"}}})
    codex = wr._modelos_painel()["provedores"]["codex"]
    efetivo = wr._MODELOS_PADRAO["codex"][1]
    assert (codex["modelo"], codex["esforco"], codex["escolhido"]) == ("gpt-6.1-terra", efetivo, True)


def test_argv_so_consulta_catalogo_do_proprio_provedor(tmp_path, monkeypatch):
    _catalogos_escolha(monkeypatch)

    def proibido():
        raise AssertionError("catalogo de outro provedor consultado")
    monkeypatch.setattr(wr, "_catalogo_muse", proibido)
    monkeypatch.setattr(wr, "_catalogo_codex", proibido)
    _ordem(tmp_path, monkeypatch, {"modelos": {
        "zcode": {"modelo": "glm-5.4", "esforco": "low"},
        "muse": {"modelo": "muse-spark-1.4", "esforco": "medium"},
        "codex": {"modelo": "gpt-6.1-terra", "esforco": "low"}}})
    assert _valor(_argv("zcode-worker"), "--model") == "glm-5.4"
    assert _valor(_argv("opencode-ask"), "--model") == "auto"


def test_prazo_restante_chega_a_consulta_do_catalogo(tmp_path, monkeypatch):
    _ordem(tmp_path, monkeypatch, {"modelos": {"zcode": {"modelo": "glm-5.4"}}})
    recebidos = []
    monkeypatch.setattr(wr, "_catalogo_zcode", lambda timeout=20: (
        recebidos.append(timeout) or {"itens": [
            {"modelo": "glm-5.4", "esforcos": ["high"]}], "erro": None}))

    wr.build_argv("zcode-worker", "/bin/zcode-worker", "plan", CWD, catalog_timeout=1.0)

    assert recebidos == [1.0]
