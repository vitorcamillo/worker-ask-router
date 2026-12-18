"""opencode-ask: vagas vindas do arquivo do painel, relidas a cada volta da espera."""

import re
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "bin" / "opencode-ask"


def _funcao() -> str:
    texto = SCRIPT.read_text(encoding="utf-8")
    achado = re.search(r"^vagas_arq=.*?^}\n", texto, re.S | re.M)
    assert achado, "vagas_atuais sumiu do opencode-ask"
    return achado.group(0)


def _vagas(env: dict) -> str:
    feito = subprocess.run(["bash", "-c", _funcao() + "vagas_atuais"], env={"PATH": "/usr/bin:/bin", "HOME": "/nao-existe", **env},
                           capture_output=True, text=True, timeout=10)
    assert feito.returncode == 0, feito.stderr
    return feito.stdout.strip()


def test_sem_arquivo_vale_2():
    assert _vagas({"OPENCODE_ASK_VAGAS_ARQ": "/nao-existe/vagas"}) == "2"


def test_arquivo_valido_vale(tmp_path):
    arq = tmp_path / "vagas"
    arq.write_text("6\n", encoding="utf-8")
    assert _vagas({"OPENCODE_ASK_VAGAS_ARQ": str(arq)}) == "6"


def test_arquivo_invalido_vale_2(tmp_path):
    arq = tmp_path / "vagas"
    for ruim in ("0\n", "9\n", "abc\n", "\n"):
        arq.write_text(ruim, encoding="utf-8")
        assert _vagas({"OPENCODE_ASK_VAGAS_ARQ": str(arq)}) == "2"


def test_variavel_vence_o_arquivo(tmp_path):
    arq = tmp_path / "vagas"
    arq.write_text("6\n", encoding="utf-8")
    assert _vagas({"OPENCODE_ASK_VAGAS_ARQ": str(arq), "OPENCODE_ASK_SLOTS": "1"}) == "1"


def test_espera_rele_a_cada_volta():
    texto = SCRIPT.read_text(encoding="utf-8")
    laco = texto[texto.index("pega_vaga() {"):]
    assert re.search(r'while :; do\n\s+slots="\$\(vagas_atuais\)"', laco)
