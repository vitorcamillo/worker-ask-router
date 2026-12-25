"""Testes de ``scripts/check_mutantes.py``: mutação dirigida por troca de texto declarada."""

import contextlib
import importlib.util
import io
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "check_mutantes.py"
_SPEC = importlib.util.spec_from_file_location("check_mutantes", SCRIPT)
check_mutantes = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(check_mutantes)

MOD = 'MARCA = "worker-ask"\nRESERVA = "automation"\n\n\ndef marca():\n    return MARCA\n'
CONFERE = ["grep", "-q", 'MARCA = "worker-ask"', "mod.py"]  # passa enquanto a marca está no arquivo
MATA = ("--mutant", "pkg/mod.py", 'MARCA = "worker-ask"', 'MARCA = ""')
VIVE = ("--mutant", "pkg/mod.py", '"automation"', '"interactive"')


def _projeto(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text(MOD, encoding="utf-8")
    return tmp_path


def _rodar(root, *args, comando=CONFERE, copia="pkg"):
    argv = ["--root", str(root), "--cwd", "pkg", *args]
    if copia:
        argv += ["--copy", copia]
    saida, erros = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(saida), contextlib.redirect_stderr(erros):
        rc = check_mutantes.main([*argv, "--", *comando])
    return SimpleNamespace(returncode=rc, stdout=saida.getvalue(), stderr=erros.getvalue())


def _relatorio(root):
    itens = ET.parse(root / "target" / "pit-reports" / "mutations.xml").getroot()
    return [(m.get("name"), m.get("line"), m.get("status"), m.get("detected")) for m in itens]


def test_mutante_morto_gera_relatorio_e_preserva_a_origem(tmp_path):
    root = _projeto(tmp_path)
    proc = _rodar(root, *MATA)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {
        "mutation_score_pct": 100.0, "mortos": 1, "sobreviventes": 0, "total": 1}
    assert _relatorio(root) == [("Texto:pkg/mod.py", "1", "KILLED", "true")]
    assert (root / "pkg" / "mod.py").read_text(encoding="utf-8") == MOD
    assert proc.stderr == ""


def test_sobrevivente_reprova_e_e_listado(tmp_path):
    root = _projeto(tmp_path)
    proc = _rodar(root, *MATA, *VIVE)
    assert proc.returncode == 1, proc.stderr
    assert json.loads(proc.stdout) == {
        "mutation_score_pct": 50.0, "mortos": 1, "sobreviventes": 1, "total": 2}
    # O segundo só sobrevive porque o primeiro foi desfeito antes: cada mutante roda sozinho.
    assert _relatorio(root) == [("Texto:pkg/mod.py", "1", "KILLED", "true"),
                                ("Texto:pkg/mod.py", "2", "SURVIVED", "false")]
    assert proc.stderr == "sobreviveu Texto:pkg/mod.py:2 '\"automation\"' → '\"interactive\"'\n"
    assert _rodar(root, "--min", "50", *MATA, *VIVE).returncode == 0
    assert _rodar(root, "--min", "50.01", *MATA, *VIVE).returncode == 1


def test_arquivo_residual_nao_mata_mutantes(tmp_path):
    root = _projeto(tmp_path)
    comando = [sys.executable, "-c", "from pathlib import Path; Path('residuo').touch(exist_ok=False)"]
    proc = _rodar(root, *MATA, *VIVE, comando=comando)
    assert proc.returncode == 1, proc.stderr
    assert json.loads(proc.stdout)["sobreviventes"] == 2


def test_base_vermelha_nao_conta_como_morte(tmp_path):
    root = _projeto(tmp_path)
    falha = ["sh", "-c", "echo saida da base; exit 3"]
    proc = _rodar(root, *MATA, comando=falha)
    assert proc.returncode == 2
    assert "saida da base" in proc.stderr
    assert "base vermelha" in proc.stderr
    assert proc.stdout == ""
    assert not (root / "target").exists()


def test_tempo_esgotado_na_base_e_infra_e_no_mutante_e_morte(tmp_path):
    root = _projeto(tmp_path)
    trava = ["sh", "-c", "grep -q 'MARCA = \"worker-ask\"' mod.py || exec sleep 60"]
    assert _rodar(root, "--timeout", "3", *MATA, comando=trava).returncode == 0
    assert _relatorio(root) == [("Texto:pkg/mod.py", "1", "KILLED", "true")]
    lento = ["sleep", "60"]
    proc = _rodar(root, "--timeout", "1", *MATA, comando=lento)
    assert (proc.returncode, "base vermelha" in proc.stderr) == (2, True)


def test_timeout_encerra_descendente(tmp_path):
    root = _projeto(tmp_path)
    trava = root / "trava"
    comando = ["sh", "-c", 'exec 9>"$1"; flock -x 9 || exit 1; sleep 4 & echo pronto >&9; wait',
               "teste", str(trava)]
    proc = _rodar(root, "--timeout", "1", *MATA, comando=comando)
    assert proc.returncode == 2
    assert trava.read_text().strip() == "pronto"
    # O sleep herda o descritor e mantém a trava enquanto estiver vivo.
    subprocess.run(["flock", "-w", "1", str(trava), "true"], check=True, timeout=3)


def test_trecho_ausente_repetido_igual_ou_fora_da_copia_e_erro(tmp_path):
    root = _projeto(tmp_path)
    (root.parent / "fora.py").write_text(MOD, encoding="utf-8")
    for arquivo, antigo, novo in (
        ("pkg/mod.py", "NAO_EXISTE", "x"),
        ("pkg/mod.py", "MARCA", "x"),  # ocorre duas vezes
        ("pkg/mod.py", "RESERVA", "RESERVA"),  # não muda nada
        ("pkg/mod.py", "", "x"),
        ("pkg/outro.py", "MARCA", "x"),
        ("../fora.py", "RESERVA", "x"),  # existe, mas fora da cópia
    ):
        proc = _rodar(root, "--mutant", arquivo, antigo, novo)
        assert proc.returncode == 2, (arquivo, antigo, proc.stderr)
        assert proc.stderr.startswith("check_mutantes: "), proc.stderr
        assert not (root / "target").exists()
    assert "ocorre 2" in _rodar(root, "--mutant", "pkg/mod.py", "MARCA", "x").stderr
    assert _rodar(root).returncode == 2  # nenhum mutante declarado
    assert _rodar(root, *VIVE, comando=[]).returncode == 2
    assert "não executa" in _rodar(root, *VIVE, comando=["/nonexistent/comando"]).stderr
    for copia in ("../fora.py", "pkg/nada"):
        assert _rodar(root, *VIVE, copia=copia).returncode == 2
    assert _rodar(root, "--cwd", "..", *VIVE).returncode == 2  # pasta do comando fora da cópia
    assert not (root / "target").exists()


def test_copy_aceita_arquivo_e_ignora_pastas_geradas(tmp_path):
    root = _projeto(tmp_path)
    (root / "pkg" / "target").mkdir()
    (root / "pkg" / "target" / "lixo.txt").write_text("x", encoding="utf-8")
    sem_gerados = ["sh", "-c", "! test -e target"]
    assert _rodar(root, "--min", "0", *VIVE, comando=sem_gerados).returncode == 0
    so_o_arquivo = ["sh", "-c", 'test "$(ls)" = mod.py']
    (root / "pkg" / "extra.py").write_text("x = 1\n", encoding="utf-8")
    assert _rodar(root, "--min", "0", *VIVE, comando=so_o_arquivo, copia="pkg/mod.py").returncode == 0


@pytest.mark.parametrize("copia,diretorio", [("pkg", False), ("pkg", True), ("", False)])
def test_recusa_link_externo(tmp_path, copia, diretorio):
    root = tmp_path / "repo"
    root.mkdir()
    _projeto(root)
    fora = tmp_path / "fora"
    fora.mkdir()
    (fora / "arquivo").write_text("externo")
    (root / "pkg" / "link").symlink_to(fora if diretorio else fora / "arquivo")
    if not copia:
        subprocess.run(["git", "init", "-q", str(root)], check=True, timeout=60)
        subprocess.run(["git", "-C", str(root), "add", "pkg"], check=True, timeout=60)
    proc = _rodar(root, *MATA, copia=copia)
    assert proc.returncode == 2, proc.stderr
    assert not (root / "target").exists()


def test_sem_copy_usa_os_arquivos_do_git(tmp_path):
    root = _projeto(tmp_path)
    (root / "pkg" / "fora_do_git.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)], check=True, timeout=60)
    subprocess.run(["git", "-C", str(root), "add", "pkg/mod.py"], check=True, timeout=60)
    ve_extra = ["sh", "-c", "! test -e fora_do_git.py"]
    assert _rodar(root, *VIVE, copia="", comando=ve_extra).returncode == 1  # base verde, mutante vive
    proc = _rodar(root, *MATA, copia="")
    assert proc.returncode == 0, proc.stderr
    assert _relatorio(root) == [("Texto:pkg/mod.py", "1", "KILLED", "true")]


def test_linha_de_comando(tmp_path):
    root = _projeto(tmp_path)
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(root), "--copy", "pkg", "--cwd", "pkg", *MATA,
         "--", *CONFERE], capture_output=True, text=True, timeout=120, check=False)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["mutation_score_pct"] == 100.0
    assert _relatorio(root) == [("Texto:pkg/mod.py", "1", "KILLED", "true")]
