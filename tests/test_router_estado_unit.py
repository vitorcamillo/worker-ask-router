"""Testes em processo do estado publicado pelo roteador."""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import worker_router as wr  # noqa: E402


def _pid_morto():
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def _arquivo_estado(ativos):
    return ativos / f"{os.getpid()}.json"


def _ler_estado(ativos):
    caminho = _arquivo_estado(ativos)
    return caminho, json.loads(caminho.read_text(encoding="utf-8"))


@pytest.fixture
def estado(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(wr, "_ESTADO", None)
    monkeypatch.setattr(wr, "_ESTADO_FAXINA", False)
    monkeypatch.setattr(wr, "_RUN", {
        "run_id": "r1",
        "task_id": "t1",
        "orchestrator": "claude",
        "mode": "write",
        "cwd": "/p",
    })
    ativos = tmp_path / "worker-ask" / "ativos"
    assert wr._ativos_dir() == ativos
    return ativos


def test_ativos_dir_termina_em_ativos_e_pai_e_state_dir(estado):
    ativos = wr._ativos_dir()
    assert ativos.name == "ativos"
    assert ativos.parent == wr._state_dir()
    assert ativos == estado


def test_publicar_estado_grava_campos_e_separadores_compactos(estado):
    wr._publicar_estado(fase="executando", executor="zcode", modelo="m", passo=1)
    caminho, dados = _ler_estado(estado)
    bruto = caminho.read_bytes()
    assert bruto.endswith(b"\n")
    assert b", " not in bruto
    assert b": " not in bruto
    assert dados["schema"] == 1
    assert dados["pid"] == os.getpid()
    assert dados["run_id"] == "r1"
    assert dados["task_id"] == "t1"
    assert dados["orchestrator"] == "claude"
    assert dados["mode"] == "write"
    assert dados["cwd"] == "/p"
    assert dados["fase"] == "executando"
    assert dados["executor"] == "zcode"
    assert dados["modelo"] == "m"
    assert dados["passo"] == 1
    assert dados["cadeia"] == []
    assert isinstance(dados["inicio"], float)
    assert isinstance(dados["atualizado"], float)
    assert dados["atualizado"] >= dados["inicio"]


def test_primeira_publicacao_sem_campos_usa_padroes(estado):
    wr._publicar_estado()
    _, dados = _ler_estado(estado)
    assert dados["fase"] == "iniciando"
    assert dados["executor"] is None
    assert dados["modelo"] is None
    assert dados["passo"] == 0


def test_publicar_estado_ajusta_permissoes_de_arquivo_e_pasta(estado):
    estado.mkdir(parents=True)
    estado.chmod(0o755)
    wr._publicar_estado(fase="executando")
    caminho = _arquivo_estado(estado)
    assert stat.S_IMODE(caminho.stat().st_mode) == 0o600
    assert stat.S_IMODE(estado.stat().st_mode) == 0o700


def test_publicar_estado_nao_deixa_temporarios(estado):
    wr._publicar_estado(fase="executando")
    assert list(estado.glob(".tmp-*")) == []


def test_segunda_publicacao_mantem_inicio_e_run_id_e_atualiza_campos(estado):
    wr._publicar_estado(fase="executando", passo=1)
    _, primeiro = _ler_estado(estado)
    wr._publicar_estado(fase="encerrando", passo=2)
    _, segundo = _ler_estado(estado)
    assert segundo["run_id"] == primeiro["run_id"] == "r1"
    assert segundo["inicio"] == primeiro["inicio"]
    assert segundo["fase"] == "encerrando"
    assert segundo["passo"] == 2
    assert segundo["atualizado"] >= primeiro["atualizado"]


def test_publicar_estado_ignora_run_none_e_evento_redo(estado, monkeypatch):
    monkeypatch.setattr(wr, "_RUN", None)
    wr._publicar_estado(fase="executando")
    assert not estado.exists()
    monkeypatch.setattr(wr, "_RUN", {
        "event": "redo",
        "run_id": "r1",
        "task_id": "t1",
        "orchestrator": "claude",
        "mode": "write",
        "cwd": "/p",
    })
    wr._publicar_estado(fase="executando")
    assert not estado.exists()


def test_publicar_estado_nao_segue_symlink_nem_sobrescreve_arquivo_regular(estado, tmp_path):
    alvo = tmp_path / "alvo"
    alvo.mkdir()
    estado.parent.mkdir(parents=True)
    estado.symlink_to(alvo, target_is_directory=True)
    wr._publicar_estado(fase="executando")
    assert list(alvo.iterdir()) == []

    estado.unlink()
    estado.write_text("arquivo-regular", encoding="utf-8")
    estado.chmod(0o644)
    wr._publicar_estado(fase="executando")
    assert estado.is_file()
    assert estado.stat().st_mode & 0o777 == 0o644
    assert not estado.is_symlink()
    assert estado.read_text(encoding="utf-8") == "arquivo-regular"


def test_faxina_na_primeira_publicacao_remove_so_json_de_pid_morto(estado):
    estado.mkdir(parents=True)
    morto = _pid_morto()
    (estado / f"{morto}.json").write_text("{}", encoding="utf-8")
    (estado / "abc.json").write_text("{}", encoding="utf-8")
    (estado / f"{morto}.txt").write_text("{}", encoding="utf-8")
    _arquivo_estado(estado).write_text("{}", encoding="utf-8")
    wr._publicar_estado(fase="executando")
    assert not (estado / f"{morto}.json").exists()
    assert (estado / "abc.json").exists()
    assert (estado / f"{morto}.txt").exists()
    assert _arquivo_estado(estado).exists()


def test_faxina_roda_uma_vez_por_processo(estado):
    wr._publicar_estado(fase="executando", passo=1)
    assert wr._ESTADO_FAXINA is True
    novo = estado / f"{_pid_morto()}.json"
    novo.write_text("{}", encoding="utf-8")
    wr._publicar_estado(fase="encerrando", passo=2)
    assert novo.exists()


def test_faxina_ativos_direto_preserva_vivo_e_erros_de_kill(estado, tmp_path, monkeypatch):
    estado.mkdir(parents=True)
    vivo = _arquivo_estado(estado)
    vivo.write_text("{}", encoding="utf-8")
    wr._faxina_ativos(estado)
    assert vivo.exists()

    negado = estado / "123456.json"
    negado.write_text("{}", encoding="utf-8")

    def nega_permissao(pid, sig):
        raise PermissionError

    monkeypatch.setattr(wr.os, "kill", nega_permissao)
    wr._faxina_ativos(estado)
    assert negado.exists()

    falha = estado / "654321.json"
    falha.write_text("{}", encoding="utf-8")

    def outro_erro(pid, sig):
        raise OSError("falha")

    monkeypatch.setattr(wr.os, "kill", outro_erro)
    wr._faxina_ativos(estado)
    assert falha.exists()
    assert vivo.exists()

    wr._faxina_ativos(tmp_path / "nao-existe")


def test_faxina_ativos_respeita_limite_de_200_arquivos(estado, monkeypatch):
    estado.mkdir(parents=True)
    for numero in range(900001, 900206):
        (estado / f"{numero}.json").write_text("{}", encoding="utf-8")

    def morto(pid, sig):
        raise ProcessLookupError

    monkeypatch.setattr(wr.os, "kill", morto)
    wr._faxina_ativos(estado)
    restantes = list(estado.glob("*.json"))
    assert len(restantes) == 5


def test_remover_estado_apaga_arquivo_do_pid_e_zera_estado(estado):
    wr._publicar_estado(fase="executando")
    caminho = _arquivo_estado(estado)
    assert caminho.exists()
    wr._remover_estado()
    assert not caminho.exists()
    assert wr._ESTADO is None


def test_remover_estado_nao_apaga_arquivo_de_outro_pid_e_tolera_estado_none(estado, monkeypatch):
    estado.mkdir(parents=True)
    caminho = _arquivo_estado(estado)
    caminho.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(wr, "_ESTADO", {"pid": os.getpid() + 1})
    wr._remover_estado()
    assert caminho.exists()
    assert wr._ESTADO is None
    monkeypatch.setattr(wr, "_ESTADO", None)
    wr._remover_estado()
    assert wr._ESTADO is None


def test_remover_estado_nao_segue_symlink_de_ativos(estado, tmp_path, monkeypatch):
    alvo = tmp_path / "alvo"
    alvo.mkdir()
    arquivo = alvo / f"{os.getpid()}.json"
    arquivo.write_text("{}", encoding="utf-8")
    estado.parent.mkdir(parents=True)
    estado.symlink_to(alvo, target_is_directory=True)
    monkeypatch.setattr(wr, "_ESTADO", {"pid": os.getpid()})
    wr._remover_estado()
    assert arquivo.exists()
    assert wr._ESTADO is None


def test_publicar_estado_ignora_falha_de_escrita_sem_deixar_arquivo_ou_temporario(
        estado, monkeypatch):
    def falha_escrita(fd, data):
        raise OSError("escrita falhou")

    fechados = []
    fechar = wr.os.close
    monkeypatch.setattr(wr.os, "close", lambda fd: (fechados.append(fd), fechar(fd))[1])
    monkeypatch.setattr(wr, "_write_all", falha_escrita)
    wr._publicar_estado(fase="executando")
    assert len(fechados) == 1  # o descritor do temporario e fechado na falha
    assert not _arquivo_estado(estado).exists()
    assert not list(estado.glob(".tmp-*"))


def test_publicar_estado_cria_state_dir_restrito_e_grava_acentos_sem_escape(estado):
    wr._publicar_estado(fase="executando", modelo="ação")
    assert estado.parent.stat().st_mode & 0o777 == 0o700
    assert "ação" in _arquivo_estado(estado).read_text(encoding="utf-8")
