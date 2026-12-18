import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

# Copia do arranjo de tests/test_runs_log.py (wrappers falsos em PATH).
FAKE_NAMES = ["zcode-worker", "muse-ask", "opencode-ask", "codex-ask", "claude-ask"]

FAKE_SCRIPT = r'''
import os, sys

name = os.path.basename(sys.argv[0])

proof = os.environ.get("FAKE_PROOF_" + name.upper().replace("-", "_"), os.environ.get("FAKE_PROOF"))
if proof:
    ativos = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.expanduser("~/.local/state")),
                          "worker-ask", "ativos")
    try:
        arquivos = sorted(f for f in os.listdir(ativos) if f.endswith(".json"))
        if len(arquivos) != 1:
            raise RuntimeError("esperado 1 arquivo, achou %r" % (arquivos,))
        with open(os.path.join(ativos, arquivos[0]), "rb") as src:
            data = src.read()
        with open(proof, "wb") as dst:
            dst.write(data)
    except Exception as e:
        with open(proof, "w", encoding="utf-8") as dst:
            dst.write("ERR:" + repr(e))
    with open(proof + ".ppid", "w", encoding="utf-8") as dst:
        dst.write(str(os.getppid()))

try:
    sys.stdin.read()
except Exception:
    pass

rc_env = "FAKE_RC_" + name.upper().replace("-", "_")
rc = int(os.environ.get(rc_env, os.environ.get("FAKE_RC", "0")))
sys.stdout.write(os.environ.get("FAKE_STDOUT_" + name.upper().replace("-", "_"), "READY:" + name))
sys.exit(rc)
'''


@pytest.fixture
def fake_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in FAKE_NAMES:
        p = bin_dir / name
        p.write_text("#!" + sys.executable + "\n" + FAKE_SCRIPT + "\n")
        p.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.setenv("WORKER_ASK_MIN_TIMEOUT", "0")
    monkeypatch.setenv("ASK_PRESENTATION_ACTIVE", "1")
    monkeypatch.delenv("ASK_PRESENTATION_FD", raising=False)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("FAKE_CWD", str(work))
    for key in ("MUSE_ASK_MODEL", "MUSE_ASK_EFFORT"):
        monkeypatch.delenv(key, raising=False)
    return {"bin": bin_dir, "state": state, "work": work, "tmp": tmp_path}


def run_cli(fake_env, extra_args, env_extra=None):
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    work = fake_env["work"]
    cmd = [sys.executable, str(ROOT / "worker_router.py"), "--cwd", str(work),
           "--orchestrator", "codex"] + extra_args
    return subprocess.run(cmd, capture_output=True, env=env, timeout=60)


def ativos_path(fake_env):
    return fake_env["state"] / "worker-ask" / "ativos"


def test_durante_execucao_publica_estado_da_execucao_real(fake_env):
    prova = fake_env["tmp"] / "prova.json"
    r = run_cli(fake_env, ["--task-id", "t1", "--mode", "write", "--allowed-file", "a.txt", "hi"],
                {"FAKE_PROOF": str(prova)})
    assert r.returncode == 0
    assert prova.exists()
    bruto = prova.read_text(encoding="utf-8")
    assert "ERR:" not in bruto
    assert len(bruto.splitlines()) == 1
    estado = json.loads(bruto)
    assert estado["schema"] == 1
    assert estado["fase"] == "executando"
    assert estado["executor"] == "zcode-worker"
    assert estado["passo"] == 1
    assert estado["task_id"] == "t1"
    assert estado["orchestrator"] == "codex"
    assert estado["mode"] == "write"
    assert estado["cwd"] == str(fake_env["work"].resolve())
    assert estado["pid"] == int((fake_env["tmp"] / "prova.json.ppid").read_text())
    assert isinstance(estado["cadeia"], list) and estado["cadeia"]


def test_sucesso_remove_estado_sem_deixar_temporarios(fake_env):
    prova = fake_env["tmp"] / "prova.json"
    r = run_cli(fake_env, ["--mode", "write", "--allowed-file", "a.txt", "hi"],
                {"FAKE_PROOF": str(prova)})
    assert r.returncode == 0
    assert prova.exists()
    ativos = ativos_path(fake_env)
    assert ativos.is_dir()
    assert not list(ativos.glob("*.json"))
    assert not list(ativos.glob(".tmp-*"))


def test_falha_remove_estado_sem_deixar_temporarios(fake_env):
    r = run_cli(fake_env, ["--mode", "write", "--allowed-file", "a.txt", "hi"],
                {"FAKE_RC": "1"})
    assert r.returncode == 1
    ativos = ativos_path(fake_env)
    assert ativos.is_dir()
    assert not list(ativos.glob("*.json"))
    assert not list(ativos.glob(".tmp-*"))


def test_modos_de_consulta_nao_criam_ativos(fake_env):
    for args in (["--stats"], ["--modelos"]):
        r = run_cli(fake_env, args)
        assert r.returncode == 0
        assert not ativos_path(fake_env).exists()


def test_ativos_como_arquivo_regular_preserva_rc_e_stdout(fake_env):
    args = ["--mode", "write", "--allowed-file", "a.txt", "hi"]
    base = run_cli(fake_env, args, {"XDG_STATE_HOME": str(fake_env["tmp"] / "state-normal")})
    assert base.returncode == 0
    bloqueado = fake_env["tmp"] / "state-bloqueado"
    sd = bloqueado / "worker-ask"
    sd.mkdir(parents=True)
    ativos = sd / "ativos"
    ativos.write_text("arquivo-regular")
    r = run_cli(fake_env, args, {"XDG_STATE_HOME": str(bloqueado)})
    assert r.returncode == base.returncode
    assert r.stdout == base.stdout
    assert ativos.is_file()
    assert ativos.read_text() == "arquivo-regular"


def test_faxina_remove_json_de_pid_morto_e_mantem_nome_nao_numerico(fake_env):
    ativos = ativos_path(fake_env)
    ativos.mkdir(parents=True)
    (ativos / "999999999.json").write_text("{}")
    (ativos / "abc.json").write_text("{}")
    r = run_cli(fake_env, ["--mode", "write", "--allowed-file", "a.txt", "hi"])
    assert r.returncode == 0
    assert not (ativos / "999999999.json").exists()
    assert (ativos / "abc.json").exists()


def test_estado_nao_contem_prompt(fake_env):
    marcador = "FRASE-MARCADOR-ESTADO-7f3a9c"
    prova = fake_env["tmp"] / "prova.json"
    r = run_cli(fake_env, ["--mode", "write", "--allowed-file", "a.txt", "tarefa " + marcador],
                {"FAKE_PROOF": str(prova)})
    assert r.returncode == 0
    bruto = prova.read_text(encoding="utf-8")
    assert "ERR:" not in bruto
    assert marcador not in bruto
    assert json.loads(bruto)["fase"] == "executando"


def test_segunda_tentativa_publica_passo_dois_e_executor_atual(fake_env):
    prova_zcode = fake_env["tmp"] / "prova-zcode.json"
    prova_muse = fake_env["tmp"] / "prova-muse.json"
    r = run_cli(fake_env, ["--mode", "write", "--allowed-file", "a.txt", "hi"],
                {"FAKE_RC_ZCODE_WORKER": "75",
                 "FAKE_PROOF_ZCODE_WORKER": str(prova_zcode),
                 "FAKE_PROOF_MUSE_ASK": str(prova_muse)})
    assert r.returncode == 0
    assert prova_zcode.exists()
    assert prova_muse.exists()
    bruto = prova_muse.read_text(encoding="utf-8")
    assert "ERR:" not in bruto
    estado = json.loads(bruto)
    assert estado["fase"] == "executando"
    assert estado["passo"] == 2
    assert estado["executor"] == "muse-ask"
