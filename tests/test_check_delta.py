"""Testes de ``scripts/check_delta.py``: cobertura e mutação do delta."""

import importlib.util
import json
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "check_delta.py"

MOD_COBERTO = """def soma(a, b):
    if a > b:
        return a - b
    return a + b


def dobro(x):
    return x * 2
"""

TESTE_COBERTO = """import mod


def test_soma_maior():
    assert mod.soma(5, 2) == 3


def test_soma_menor():
    assert mod.soma(2, 5) == 7


def test_dobro():
    assert mod.dobro(3) == 6
"""

MOD_PARCIAL = """def escolhe(x):
    if x > 0:
        return "positivo"
    return "negativo"
"""

TESTE_PARCIAL = """import mod


def test_positivo():
    assert mod.escolhe(1) == "positivo"
"""

MOD_CLASSIFICA = """def classifica(n):
    if n > 0:
        return "positivo"
    return "nao_positivo"
"""

TESTE_FORTE = """import mod


def test_positivo():
    assert mod.classifica(1) == "positivo"


def test_negativo():
    assert mod.classifica(-1) == "nao_positivo"
"""

TESTE_FRACO = """import mod


def test_chama():
    mod.classifica(1)
"""

MOD_ALVO = """def alvo(x):
    return x + 1


def ignorada(x):
    if x:
        return 1
    return 2
"""

TESTE_ALVO = """import mod


def test_alvo():
    assert mod.alvo(1) == 2
"""


def _repositorio(tmp_path: Path, mod_source: str, teste_source: str) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "mod.py").write_text(mod_source, encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_mod.py").write_text(teste_source, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True, timeout=60)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], cwd=repo, check=True, timeout=60)
    return repo


def _executar(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=300,
    )


def _metricas(saida: str) -> dict:
    linhas = [linha for linha in saida.strip().splitlines() if linha.strip()]
    assert linhas, "stdout vazio"
    return json.loads(linhas[-1])


def _quality_gate():
    spec = importlib.util.spec_from_file_location(
        "quality_gate_sob_teste", ROOT / "scripts" / "quality_gate.py"
    )
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


@pytest.mark.parametrize("opcao", ["--password1", "--password2", "--password3"])
def test_gate_mysqladmin_senha_interativa_numerada(opcao):
    gate = _quality_gate()
    argv = ["mysqladmin", opcao, "password", "FICTICIO"]
    assert gate._argv_publico(argv, {}) == argv[:-1] + [gate._MASCARA]


@pytest.mark.parametrize("separador", [",", "&", ";"])
def test_gate_senha_numerada_com_token_adjacente(separador):
    gate = _quality_gate()
    saida = gate._redigir(f'--password1=EXEMPLO{separador}token="MARCADOR"')
    assert "MARCADOR" not in saida
    assert saida.startswith(f"--password1={gate._MASCARA}{separador}token=")
    assert gate._redigir(f"--password1=EXEMPLO{separador}RESTO") == f"--password1={gate._MASCARA}"


@pytest.mark.parametrize("separador", [",", "&", ";"])
def test_gate_url_com_senha_numerada_adjacente(separador):
    gate = _quality_gate()
    saida = gate._redigir(f"https://u:abc@host{separador}--password1=se@nha")
    assert saida == gate._MASCARA
    saida = gate._redigir(f"https://u:abc@host{separador}--password1=PRI@MEIRA{separador}--password2=SEGUNDA")
    assert saida == gate._MASCARA


@pytest.mark.parametrize("aspa", ["'", '"'])
@pytest.mark.parametrize("senha", ["parte{0}!RESTO", "parte{0}{0}RESTO", "{0}!RESTO", "parte!{0}RESTO"])
@pytest.mark.parametrize("atribuicao", ["=", "= ", " = ", "\t:\t"])
@pytest.mark.parametrize("sufixo", ["", "@site"])
def test_gate_url_com_aspa_interna(aspa, senha, atribuicao, sufixo):
    gate = _quality_gate()
    saida = gate._redigir(f"https://u:abc@host;--password1{atribuicao}{senha.format(aspa)}{sufixo}")
    assert saida == gate._MASCARA


@pytest.mark.parametrize("senha", ["parte RESTO", r'parte\" meio RESTO'])
def test_gate_url_com_senha_entre_aspas_escapadas_em_json(senha):
    gate = _quality_gate()
    comando = f'https://u:abc@host;--password1="{senha}"'
    saida = gate._redigir(json.dumps({"cmd": comando, "status": "ok"}))
    assert saida == gate._MASCARA


def test_gate_url_ambigua_em_json_compacto():
    # A sequência de aspas e vírgula também pode integrar a senha: oculta a saída inteira.
    gate = _quality_gate()
    saida = gate._redigir('{"a":"https://u:abc@host;--password1=X1","status":"ok"}')
    assert saida == gate._MASCARA


@pytest.mark.parametrize("atribuicao", ["=", "= ", " = "])
def test_gate_url_ambigua_oculta_argv_e_saidas(atribuicao):
    gate = _quality_gate()
    trocas = {}
    url = f"https://u:abc;--password1{atribuicao}EXEMPLO123@host"
    tudo = {"argv": [gate._MASCARA], "stdout": gate._MASCARA, "stderr": gate._MASCARA}
    for argv in (["curl", url, "EXEMPLO123"], ["sh", "-c", f"curl {url}; echo EXEMPLO123"]):
        publico = gate._argv_publico(argv, trocas)
        assert gate._saidas_publicas(publico, "EXEMPLO123", "", trocas) == tudo
    assert gate._saidas_publicas(["app"], url, "EXEMPLO123", {}) == tudo
    assert gate._saidas_publicas(["app"], "EXEMPLO123", url, {}) == tudo
    assert gate._argv_publico(["app", "EXEMPLO123"], trocas) == ["app", gate._MASCARA]


@pytest.mark.parametrize("canal", ["stdout", "stderr"])
@pytest.mark.parametrize("texto", ["https://u:abc;--password1=EXEMPLO123@host", "--password1=EXEMPLO123"])
def test_gate_segredo_so_na_saida_protege_outros_comandos(tmp_path, canal, texto):
    gate = _quality_gate()
    plano = gate.novo_plano(tmp_path)
    repetir = [sys.executable, "-c", "import sys; print(sys.argv[1])", "EXEMPLO123"]
    (tmp_path / "saida.txt").write_text(texto)
    gerar = [sys.executable, "-c", f"import sys; print(open('saida.txt').read(), file=sys.{canal})"]
    plano["checks"]["unit"]["commands"] = [repetir, gerar, repetir]
    relatorio = gate.executar_plano(plano)
    resultados = relatorio["checks"]["unit"]["command_results"]
    assert [r["returncode"] for r in resultados] == [0, 0, 0]
    if texto.startswith("https"):
        assert resultados[1][canal] == gate._MASCARA
    assert "EXEMPLO123" not in json.dumps(relatorio)


def test_gate_segredos_da_saida_preservam_status_e_evidencia(tmp_path):
    gate = _quality_gate()
    plano = gate.novo_plano(tmp_path)
    evidencia = "test_postgres.py"
    (tmp_path / evidencia).touch()
    (tmp_path / "saida.txt").write_text("postgres://postgres:postgres@localhost/db\nhttp://x token=PASS")
    plano["checks"]["unit"].update(
        commands=[[sys.executable, "-c", "print(open('saida.txt').read())"]],
        evidence=[evidencia],
    )
    relatorio = gate.executar_plano(plano)
    unit = relatorio["checks"]["unit"]
    assert unit["status"] == "PASS"
    assert evidencia in unit["evidence"]
    assert not any(erro.startswith("unit:") for erro in gate.validar_relatorio(relatorio))


@pytest.mark.parametrize("contato", ["a@b.com", '"a@b.com"', "'a@b.com'", '"a@b.com",'])
@pytest.mark.parametrize("prefixo", ["", 'status "ok" '])
def test_gate_email_separado_da_url_preserva_a_saida(contato, prefixo):
    gate = _quality_gate()
    saida = gate._saidas_publicas(["app"], f"{prefixo}https://h/?--password1=abc contato {contato}\n4 passed", "", {})
    assert saida["stdout"] == f"{prefixo}https://h/?--password1={gate._MASCARA} contato {contato}\n4 passed"


def test_gate_curl_senha_codificada_na_saida():
    gate = _quality_gate()
    trocas = {}
    publico = gate._argv_publico(["curl", "--user", "ana:prefixToken=FICTICIO"], trocas)
    assert publico == ["curl", "--user", "ana:" + gate._MASCARA]
    assert gate._redigir(gate._ocultar("prefixToken%3DFICTICIO", trocas)) == gate._MASCARA


@pytest.mark.parametrize("opcao", ["-fsSu", "-fsSU"])
def test_gate_oculta_senha_curl_agrupada(opcao):
    gate = _quality_gate()
    publico = gate._argv_publico(["curl", opcao + "usuario:FICTICIO"], {})
    assert publico == ["curl", opcao + "usuario:" + gate._MASCARA]


@pytest.mark.parametrize("opcao,valor,prefixo", [
    ("--cookie", "--user=FICTICIO", ""),
    ("--user", "--id=abc:FICTICIO", "--id=abc:"),
    ("--proxy-user", "--id=abc:FICTICIO", "--id=abc:"),
])
def test_gate_curl_argumento_obrigatorio_parece_opcao(opcao, valor, prefixo):
    gate = _quality_gate()
    publico = gate._argv_publico(["curl", opcao, valor, "--silent"], {})
    assert publico == ["curl", opcao, prefixo + gate._MASCARA, "--silent"]


@pytest.mark.parametrize("arg", [
    "-dusername=joao&password=FICTICIO&next=http://x",
    "-buid=FICTICIO; exp=12:30",
    "-dgrupo=1&token=FICTICIO&hora=12:30",
    "-Fuser=a;token=FICTICIO;u=http://x",
    "-fsSujoao&password=FICTICIO:senha",
])
def test_gate_mascara_dados_curl(arg):
    assert "FICTICIO" not in _quality_gate()._argv_publico(["curl", arg], {})[1]


def test_gate_bloqueia_link_antes_de_executar(tmp_path):
    gate = _quality_gate()
    destino = tmp_path / "original.txt"
    destino.write_text("original")
    link = tmp_path / "lcov.info"
    link.symlink_to(destino)
    plano = gate.novo_plano(tmp_path)
    plano["checks"]["coverage"]["commands"] = [
        [sys.executable, "-c", "from pathlib import Path; Path('lcov.info').write_text('novo')"]
    ]
    check = gate.executar_plano(plano)["checks"]["coverage"]
    assert destino.read_text() == "original"
    assert link.is_symlink()
    assert check["status"] == "BLOCKED"
    assert check["command_results"] == []


@pytest.mark.parametrize("interno, regravar", [(False, True), (False, False), (True, True)])
def test_jacoco_por_link(tmp_path, interno, regravar):
    gate = _quality_gate()
    raiz = tmp_path / "projeto"
    raiz.mkdir()
    destino = (raiz if interno else tmp_path) / "saida"
    arquivo = destino / "site/jacoco/jacoco.xml"
    arquivo.parent.mkdir(parents=True)
    xml = ('<report><counter type="LINE" missed="1" covered="9"/>'
           '<counter type="BRANCH" missed="0" covered="1"/></report>')
    antigo = xml.replace('covered="9"', 'covered="8"')
    arquivo.write_text(antigo)
    (raiz / "target").symlink_to(destino, target_is_directory=True)
    plano = gate.novo_plano(raiz)
    gravar = f"from pathlib import Path; Path('target/site/jacoco/jacoco.xml').write_text({xml!r})"
    plano["checks"]["coverage"].update(
        commands=[[sys.executable, "-c", gravar if regravar else "pass"]],
        thresholds={"coverage_line_pct": 90},
    )
    rel = gate.executar_plano(plano)
    assert arquivo.read_text() == (xml if regravar else antigo)
    assert rel["checks"]["coverage"]["status"] == ("PASS" if interno else "BLOCKED")
    assert rel["metrics"]["coverage_line_pct"] == (90.0 if interno else None)


@pytest.mark.parametrize("origem", ["antiga", "manual"])
def test_gate_exige_metricas_da_execucao_atual(tmp_path, origem):
    gate = _quality_gate()
    plano = gate.novo_plano(tmp_path)
    if origem == "antiga":
        (tmp_path / "lcov.info").write_text("SF:mod.py\nDA:1,1\nBRDA:1,0,0,1\nend_of_record\n")
        xml = tmp_path / "target/pit-reports/mutations.xml"
        xml.parent.mkdir(parents=True)
        xml.write_text('<mutations><mutation detected="true"/></mutations>')
    else:
        plano["metrics"].update(dict.fromkeys(gate.METRICAS_CRITICAS, 100))
    for categoria, nomes in gate._METRICAS_BLOCO.items():
        plano["checks"][categoria].update(
            commands=[[sys.executable, "-c", "pass"]], thresholds=dict.fromkeys(nomes, 100)
        )
        if origem == "antiga":
            assert gate._medir(tmp_path, categoria, {}) == dict.fromkeys(nomes, 100)
    relatorio = gate.executar_plano(plano)
    for categoria in ("coverage", "mutation"):
        check = relatorio["checks"][categoria]
        assert check["command_results"][0]["returncode"] == 0
        assert check["status"] == "BLOCKED"
    assert all(relatorio["metrics"][nome] is None for nome in gate.METRICAS_CRITICAS)


def test_coverage_completo_grava_jacoco_e_zera_perdas(tmp_path):
    repo = _repositorio(tmp_path, MOD_COBERTO, TESTE_COBERTO)
    resultado = _executar(
        "coverage",
        "--root",
        str(repo),
        "--source",
        "mod.py",
        "--functions",
        "soma,dobro",
        "--tests",
        "tests/test_mod.py",
        cwd=repo,
    )
    assert resultado.returncode == 0, resultado.stderr
    metricas = _metricas(resultado.stdout)
    assert metricas["coverage_line_pct"] == 100.0
    assert metricas["coverage_branch_pct"] == 100.0

    jacoco = ET.parse(repo / "target" / "site" / "jacoco" / "jacoco.xml").getroot()
    contadores = {
        contador.get("type"): (int(contador.get("covered")), int(contador.get("missed")))
        for contador in jacoco.findall("counter")
    }
    assert contadores["LINE"] == (6, 0)
    assert contadores["BRANCH"] == (2, 0)

    # O quality_gate precisa enxergar a métrica a partir do XML gerado.
    coletado = _quality_gate()._medir(repo, "coverage", {})
    assert coletado["coverage_line_pct"] == 100.0
    assert coletado["coverage_branch_pct"] == 100.0


def test_coverage_abaixo_do_minimo_sai_1(tmp_path):
    repo = _repositorio(tmp_path, MOD_PARCIAL, TESTE_PARCIAL)
    resultado = _executar(
        "coverage",
        "--root",
        str(repo),
        "--source",
        "mod.py",
        "--functions",
        "escolhe",
        "--tests",
        "tests/test_mod.py",
        "--line-min",
        "100",
        "--branch-min",
        "0",
        cwd=repo,
    )
    assert resultado.returncode == 1, resultado.stderr
    metricas = _metricas(resultado.stdout)
    assert metricas["coverage_line_pct"] < 100.0
    assert "linhas não cobertas" in resultado.stderr


def test_coverage_so_mede_as_funcoes_pedidas(tmp_path):
    repo = _repositorio(tmp_path, MOD_ALVO, TESTE_ALVO)
    resultado = _executar(
        "coverage",
        "--root",
        str(repo),
        "--source",
        "mod.py",
        "--functions",
        "alvo",
        "--tests",
        "tests/test_mod.py",
        "--line-min",
        "100",
        "--branch-min",
        "100",
        cwd=repo,
    )
    assert resultado.returncode == 0, resultado.stderr
    metricas = _metricas(resultado.stdout)
    assert metricas["coverage_line_pct"] == 100.0
    assert metricas["coverage_branch_pct"] == 100.0
    assert metricas["linhas_cobertas"] == 2
    assert metricas["linhas_perdidas"] == 0


def test_mutacao_forte_score_100(tmp_path):
    repo = _repositorio(tmp_path, MOD_CLASSIFICA, TESTE_FORTE)
    resultado = _executar(
        "mutation",
        "--root",
        str(repo),
        "--source",
        "mod.py",
        "--functions",
        "classifica",
        "--tests",
        "tests/test_mod.py",
        cwd=repo,
    )
    assert resultado.returncode == 0, resultado.stderr
    metricas = _metricas(resultado.stdout)
    assert metricas["mutation_score_pct"] == 100.0
    assert metricas["mortos"] == metricas["total"]
    assert metricas["sobreviventes"] == 0

    xml = ET.parse(repo / "target" / "pit-reports" / "mutations.xml").getroot()
    mutacoes = xml.findall("mutation")
    assert mutacoes
    assert all(mutacao.get("detected") == "true" for mutacao in mutacoes)
    coletado = _quality_gate()._medir(repo, "mutation", {})
    assert coletado["mutation_score_pct"] == 100.0


def test_mutacao_fraca_sai_1_e_lista_sobrevivente(tmp_path):
    repo = _repositorio(tmp_path, MOD_CLASSIFICA, TESTE_FRACO)
    resultado = _executar(
        "mutation",
        "--root",
        str(repo),
        "--source",
        "mod.py",
        "--functions",
        "classifica",
        "--tests",
        "tests/test_mod.py",
        "--min",
        "80",
        cwd=repo,
    )
    assert resultado.returncode == 1, resultado.stderr
    metricas = _metricas(resultado.stdout)
    assert metricas["mutation_score_pct"] < 80.0
    assert metricas["sobreviventes"] > 0
    assert "→" in resultado.stderr

    xml = ET.parse(repo / "target" / "pit-reports" / "mutations.xml").getroot()
    assert any(mutacao.get("detected") == "false" for mutacao in xml.findall("mutation"))


def test_funcao_inexistente_sai_2(tmp_path):
    repo = _repositorio(tmp_path, MOD_COBERTO, TESTE_COBERTO)
    resultado = _executar(
        "coverage",
        "--root",
        str(repo),
        "--source",
        "mod.py",
        "--functions",
        "nao_existe",
        "--tests",
        "tests/test_mod.py",
        cwd=repo,
    )
    assert resultado.returncode == 2
    assert "não encontrada" in resultado.stderr


def _gate_saidas(tmp_path, textos, canal, args=()):
    gate = _quality_gate()
    plano = gate.novo_plano(tmp_path)
    comandos = []
    for i, texto in enumerate(textos):
        (tmp_path / f"s{i}").write_text(texto)
        comandos.append([sys.executable, "-c", f"import sys;sys.{canal}.write(open('s{i}').read())", *args])
    plano["checks"]["unit"]["commands"] = comandos
    unit = gate.executar_plano(plano)["checks"]["unit"]
    assert unit["status"] == "PASS"
    assert unit["commands"] == [item["argv"] for item in unit["command_results"]]
    return unit["command_results"]


@pytest.mark.parametrize("canal", ["stdout", "stderr"])
def test_gate_senha_curta_colada_some_e_texto_comum_fica(tmp_path, canal):
    texto = "tests/test_login.py unittest [REDACTED] -ptest"
    args = ["-ptest", "xtest9", "src/login.py"]
    resultados = _gate_saidas(tmp_path, [texto, "postgres://ana:test@h/db", texto], canal, args)
    for item in (resultados[0], resultados[2]):
        assert item["argv"][3:] == ["-p[REDACTED]", "[REDACTED]", "src/login.py"]
        assert item[canal] == "tests/test_login.py unittest [REDACTED] -p[REDACTED]"


@pytest.mark.parametrize("canal", ["stdout", "stderr"])
@pytest.mark.parametrize("linha", ["test_reset_password: PASS", "test_token: ok", "password: 12345", 'test_password="PASS"'])
def test_gate_resultado_de_teste_nao_vira_senha(tmp_path, canal, linha):
    texto = "3 PASS, ok, 12345"
    resultados = _gate_saidas(tmp_path, [texto, linha, texto], canal)
    assert resultados[0][canal] == resultados[2][canal] == texto


@pytest.mark.parametrize("canal", ["stdout", "stderr"])
@pytest.mark.parametrize("linha", ["postgres://ana:true@h/db", "--password1=true", '--password="alpha true"'])
def test_gate_palavra_de_resultado_em_credencial_some(tmp_path, canal, linha):
    resultados = _gate_saidas(tmp_path, ["valor true", linha, "valor true"], canal)
    assert resultados[0][canal] == resultados[2][canal] == "valor [REDACTED]"


@pytest.mark.parametrize("canal", ["stdout", "stderr"])
@pytest.mark.parametrize("senha, trecho", [
    ("!true!", "!true!"), ("alpha ok", "ok"), ("alpha 123", "123"), ("alpha !!!", "!!!"),
    ("alpha (abc) x", "abc"), ("alpha Bearer EXEMPLO9 ok", "alpha"), ("alpha Bearer EXEMPLO9 ok", "ok"),
])
def test_gate_senha_pontuada_ou_composta(tmp_path, canal, senha, trecho):
    texto = f"valor {trecho}"
    resultados = _gate_saidas(tmp_path, [texto, f'password="{senha}"', texto], canal)
    assert resultados[0][canal] == resultados[2][canal] == "valor [REDACTED]"


@pytest.mark.parametrize("args, texto, esperado", [
    (["--password", "alpha beta; gamma"], "beta", "[REDACTED]"),
    (["--password", "alpha (beta) gamma"], "beta", "[REDACTED]"),
    (["--cookie", "sid=ZEBRA9999; priority=A&BETA9999"], "A&BETA9999 -", "[REDACTED] -"),
    (["--cookie", "sid=ZEBRA9999; priority=X"], "X -", "[REDACTED] -"),
    (["--cookie", "sess=uid=ana&tok=SEGREDO99"], "SEGREDO99", "[REDACTED]"),
    (["--cookie", "sid=ZEBRA9999,resto; b=c"], "ZEBRA9999", "[REDACTED]"),
    (["--cookie", "sid=ALFA9999&b=BETA9999=="], "ALFA9999 BETA9999", "[REDACTED] [REDACTED]"),
    (["--cookie", "sid=ALFA9999%26b%3DBETA9999"], "ALFA9999 BETA9999", "[REDACTED] [REDACTED]"),
    (["--cookie", "a=AAAA1111, b=BBBB2222"], "AAAA1111 BBBB2222", "[REDACTED] [REDACTED]"),
    (["--cookie", "theme=1; x=-; y=/"], "1 passed - a / b", "[REDACTED] passed - a / b"),
    (["-H", "Set-Cookie: sid=ZEBRA9999; Path=/admin; Priority=High"], "ZEBRA9999 /admin High", "[REDACTED] /admin High"),
    (["--cookie", "sid=ZEBRA9999; priority=EXEMPLO9"], "EXEMPLO9 -", "[REDACTED] -"),
    (["--cookie", "sid=ZEBRA9999; Path=/admin; Secure"], "ZEBRA9999 /admin Secure", "[REDACTED] /admin Secure"),
])
def test_gate_delimitadores_e_atributos_de_cookie(tmp_path, args, texto, esperado):
    assert _gate_saidas(tmp_path, [texto], "stdout", args)[0]["stdout"] == esperado


def test_gate_sufixo_cookie_com_muitos_iguais_internos():
    gate = _quality_gate()
    valor = "=" * 8000 + "a"
    inicio = time.process_time()
    partes = gate._partes_cookie(valor + "%3D=%3d")
    assert time.process_time() - inicio < 1
    assert valor in partes


def test_gate_partes_de_set_cookie_na_saida(tmp_path):
    texto = "ZEBRA9999 SEGREDO99 /admin"
    linha = "Set-Cookie: sid=ZEBRA9999,resto&tok=SEGREDO99; Path=/admin"
    resultados = _gate_saidas(tmp_path, [texto, linha, texto], "stdout")
    assert resultados[0]["stdout"] == resultados[2]["stdout"] == "[REDACTED] [REDACTED] /admin"


@pytest.mark.parametrize("canal", ["stdout", "stderr"])
@pytest.mark.parametrize("cookie", [
    'sid=ALFA9999%26"BETA9999=="', 'sid=ALFA9999%2C"BETA9999=="%2Cc=X', 'sid="ALFA9999=="%26b="BETA9999=="',
    "sid='ALFA9999'%2Cb='BETA9999'", 'sid="ALFA9999"%3Bb="BETA9999"', 'sid="ALFA9999"%20b="BETA9999"',
    'sid%3D"ALFA9999"&b%3D"BETA9999"', "sid=ALFA9999&b='BETA9999'",
])
def test_gate_cookie_com_separador_codificado_e_aspas(tmp_path, canal, cookie):
    texto = "ALFA9999 BETA9999"
    resultados = _gate_saidas(tmp_path, [texto, f"Cookie: {cookie}\ncontinua", texto], canal)
    assert resultados[0][canal] == resultados[2][canal] == "[REDACTED] [REDACTED]"
    assert "9999" not in resultados[1][canal]
    assert resultados[1][canal].endswith("\ncontinua")


@pytest.mark.parametrize("canal", ["stdout", "stderr"])
@pytest.mark.parametrize("bruto,decodificado", [
    ("BETA%2B9999", "BETA+9999"),
    ("BETA%2B9999%3D", "BETA+9999="),
])
def test_gate_cookie_com_fragmento_percentual(tmp_path, canal, bruto, decodificado):
    texto = f"{bruto} {decodificado}"
    linha = f"Cookie: sid=ALFA9999%26b%3D{bruto}"
    resultados = _gate_saidas(tmp_path, [texto, linha, texto], canal)
    assert resultados[0][canal] == resultados[2][canal] == "[REDACTED] [REDACTED]"


@pytest.mark.parametrize("cookie, texto, visivel", [
    ("sid=FIRST999&ALFA%26BETA", "ALFA%26BETA", "[REDACTED]"),
    ("sid=ALFA9999%26b%3DXYZ status=200", "XYZ 200 OK", "[REDACTED] 200 OK"),
    ("sid=ALFA9999%26BETA9999 status=200", "ALFA9999 BETA9999 200 OK", "[REDACTED] [REDACTED] 200 OK"),
])
def test_gate_cookie_nao_revela_trecho_nem_apaga_vizinho(tmp_path, cookie, texto, visivel):
    resultados = _gate_saidas(tmp_path, [texto, f"Cookie: {cookie}", texto], "stdout")
    assert resultados[0]["stdout"] == resultados[2]["stdout"] == visivel


def test_gate_oculta_antes_de_cortar_a_saida(tmp_path):
    texto = "DEMO9999" + " " * 1996
    resultados = _gate_saidas(tmp_path, [texto, 'password="alpha DEMO9999"', texto], "stdout")
    for item in (resultados[0], resultados[2]):
        assert len(item["stdout"]) == 2000
        assert "9999" not in item["stdout"]


@pytest.mark.parametrize("args, visivel", [
    (["--password=alpha EXEMPLO9"], False), (["--password", "alpha; EXEMPLO9"], False),
    (["-H", "Cookie: sid=ZEBRA9999; Path=/; EXEMPLO9"], True),
])
def test_gate_palavras_da_senha_do_comando_somem_dos_outros(tmp_path, args, visivel):
    gate = _quality_gate()
    plano = gate.novo_plano(tmp_path)
    plano["checks"]["unit"]["commands"] = [[sys.executable, "-c", "print('v EXEMPLO9 f')"], ["curl", *args, "h"]]
    unit = gate.executar_plano(plano)["checks"]["unit"]
    esperado = "v EXEMPLO9 f" if visivel else "v [REDACTED] f"
    assert unit["command_results"][0]["stdout"].strip() == esperado
    assert "ZEBRA9999" not in json.dumps(unit)
