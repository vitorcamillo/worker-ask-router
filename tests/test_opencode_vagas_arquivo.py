"""opencode-ask: vagas vindas do arquivo do painel, relidas a cada volta da espera."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import availability as av

SCRIPT = Path(__file__).resolve().parent.parent / "bin" / "opencode-ask"


def _trecho():
    texto = SCRIPT.read_text(encoding="utf-8")
    return texto[texto.index("vagas_arq="):texto.index("\npega_vaga;")]


def _executa(tmp_path, codigo, slots=""):
    return subprocess.run(
        ["bash", "-c", codigo], cwd=tmp_path, timeout=5, capture_output=True, text=True,
        env={"PATH": "/usr/bin:/bin", "OPENCODE_ASK_VAGAS_ARQ": str(tmp_path / "vagas"),
             "OPENCODE_ASK_SLOTS": slots},
    )


@pytest.mark.parametrize("dados,env,esperado", [
    (None, "", 2), (b"1", "", 1), (b"6\n", "", 6), (b"8\r\n", "", 8),
    (b"6\n", "1", 1), (b"6\n", "9", None), (b"6\n", "16", None),
    (b"6\n", "01", None), (b"6\n", "1\n", None),
    *((ruim, "", 2) for ruim in (
        b"0\n", b"9\n", b"abc\n", b"\n", b"6\nfoo\n", b"6\xff", b"6\x00", b"6\n\n",
    )),
])
def test_paridade_vagas(tmp_path, monkeypatch, dados, env, esperado):
    monkeypatch.delenv("WORKER_ASK_SLOT_PROBE", raising=False)
    monkeypatch.setenv("WORKER_ASK_OPENCODE_VAGA_DIR", str(tmp_path))
    arq = tmp_path / "vagas"
    monkeypatch.setenv("OPENCODE_ASK_VAGAS_ARQ", str(arq))
    codigo = _trecho() + '\necho "$slots"'
    if dados is not None:
        arq.write_bytes(dados)
    monkeypatch.setenv("OPENCODE_ASK_SLOTS", env)
    sonda = av.slots("opencode-ask")
    feito = _executa(tmp_path, codigo, env)
    if esperado is None:
        assert feito.returncode == 1 and sonda is None, env
    else:
        assert feito.returncode == 0, feito.stderr
        assert int(feito.stdout) == sonda["max"] == esperado, (dados, env)


def test_fifo_sem_dados_usa_duas_vagas(tmp_path):
    arq = tmp_path / "vagas"
    os.mkfifo(arq)
    feito = _executa(tmp_path, 'OPENCODE_ASK_WAIT=0\n' + _trecho() + '\necho "$slots"')
    assert feito.returncode == 0 and feito.stdout == "2\n"
    sonda = subprocess.run(
        [sys.executable, "-B", "-c", 'import availability as av; print(av.slots("opencode-ask")["max"])'],
        cwd=SCRIPT.parent.parent, timeout=5, capture_output=True, text=True,
        env={"OPENCODE_ASK_VAGAS_ARQ": str(arq), "WORKER_ASK_OPENCODE_VAGA_DIR": str(tmp_path)},
    )
    assert sonda.returncode == 0 and sonda.stdout == "2\n", sonda.stderr


def test_espera_rele_a_cada_volta(tmp_path):
    (tmp_path / "vagas").write_bytes(b"1\n")
    trecho = _trecho().replace("/tmp/opencode-ask-$(id -u).vaga", "./vaga")
    assert "/tmp/" not in trecho
    feito = _executa(tmp_path, trecho + """
exec 9>>vaga1
flock -n 9 || exit 1
sleep() { [[ "$slots" == 1 && $(cat "$vagas_arq") == 1 ]] || exit 1; echo 2 > "$vagas_arq"; }
pega_vaga || exit 1
echo $$
""")
    assert feito.returncode == 0, feito.stderr
    assert (tmp_path / "vaga2").read_text() == feito.stdout
