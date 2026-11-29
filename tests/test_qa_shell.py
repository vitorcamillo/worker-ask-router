"""Testes do bin/qa-shell: rede fechada dos comandos Bash do agente QA.

Os casos de rede usam bwrap real (skip quando --unshare-net nao funciona nesta
maquina). Servidores sao locais do proprio teste (TCP no host e HTTP em socket
Unix); nenhum servico externo ou credencial e usado.
"""
import os
import shutil
import socket
import socketserver
import subprocess
import threading
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]
ORIGEM_QA_SHELL = RAIZ / "bin" / "qa-shell"
ORIGEM_QA_SOCKETS = RAIZ / "bin" / "qa-unix-sockets.py"
TEM_BWRAP = shutil.which("bwrap") is not None


def _bwrap_isolado():
    if not TEM_BWRAP or not ORIGEM_QA_SHELL.is_file():
        return False
    try:
        proc = subprocess.run(
            ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
             "--unshare-net", "--die-with-parent", "--", "true"],
            capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


REDE_ISOLADA = _bwrap_isolado()
precisa_rede = pytest.mark.skipif(
    not REDE_ISOLADA, reason="bwrap --unshare-net indisponivel nesta maquina")
precisa_bwrap = pytest.mark.skipif(
    not TEM_BWRAP, reason="bwrap ausente nesta maquina")


@pytest.fixture(scope="module")
def qa_shell(tmp_path_factory):
    if not ORIGEM_QA_SHELL.is_file():
        pytest.skip("bin/qa-shell ausente")
    destino = tmp_path_factory.mktemp("qa-shell") / "qa-shell"
    shutil.copyfile(ORIGEM_QA_SHELL, destino)
    shutil.copyfile(ORIGEM_QA_SOCKETS, destino.with_name("qa-unix-sockets.py"))
    destino.chmod(0o755)
    return destino


def _env(**extra):
    base = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
        "LANG": "C.UTF-8",
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
    }
    base.pop("REVISOR_QA_ALVOS", None)
    base.update(extra)
    return base


def _run(qa_shell, cmd, cwd, **extra):
    return subprocess.run(
        [str(qa_shell), cmd], cwd=str(cwd), env=_env(**extra),
        capture_output=True, text=True, timeout=180,
        stdin=subprocess.DEVNULL)


def _porta_livre():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _HandlerHTTP(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            self.rfile.readline()
            while True:
                linha = self.rfile.readline()
                if not linha or linha in (b"\r\n", b"\n"):
                    break
            corpo = b"alvo-ok\n"
            self.wfile.write(
                b"HTTP/1.0 200 OK\r\nContent-Length: %d\r\n\r\n" % len(corpo)
                + corpo)
            self.wfile.flush()
        except OSError:
            pass


class _ServidorUnix(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True


def test_uso_exige_exatamente_um_argumento(qa_shell, tmp_path):
    for argv in ([], ["a", "b"]):
        proc = subprocess.run(
            [str(qa_shell), *argv], cwd=str(tmp_path), env=_env(),
            capture_output=True, text=True, timeout=30,
            stdin=subprocess.DEVNULL)
        assert proc.returncode == 2, (argv, proc.stdout, proc.stderr)
        assert 'qa-shell: uso: qa-shell "<comando>"' in proc.stderr


def test_sem_bwrap_falha_fechado(qa_shell, tmp_path):
    fakebin = tmp_path / "bin-sem-bwrap"
    fakebin.mkdir()
    bash = shutil.which("bash")
    assert bash is not None
    os.symlink(bash, fakebin / "bash")
    proc = _run(qa_shell, "true", tmp_path, PATH=str(fakebin))
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert ("qa-shell: bwrap ausente; comando do QA não roda com rede aberta"
            in proc.stderr)


@precisa_rede
def test_sem_alvos_porta_do_host_fica_inalcancavel(qa_shell, tmp_path):
    servidor = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    servidor.bind(("127.0.0.1", 0))
    servidor.listen(1)
    porta = servidor.getsockname()[1]
    try:
        proc = _run(
            qa_shell, "exec 3<>/dev/tcp/127.0.0.1/%d" % porta, tmp_path)
    finally:
        servidor.close()
    assert proc.returncode != 0, (proc.stdout, proc.stderr)


@precisa_rede
@pytest.mark.parametrize("em_run", [False, True])
def test_alvo_publicado_em_loopback_e_demais_portas_recusadas(qa_shell, tmp_path, em_run):
    """Alvo sob /run (onde a guarda fica) volta por bind por cima do tmpfs."""
    if em_run and not os.access(RUN_USER, os.W_OK):
        pytest.skip("/run/user/<uid> indisponivel")
    import tempfile
    base = Path(tempfile.mkdtemp(prefix="qa-alvo-", dir=RUN_USER)) if em_run else tmp_path
    sock_path = base / "alvo.sock"
    servidor = _ServidorUnix(str(sock_path), _HandlerHTTP)
    thread = threading.Thread(target=servidor.serve_forever, daemon=True)
    thread.start()
    host = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    host.bind(("127.0.0.1", 0))
    host.listen(1)
    porta_host = host.getsockname()[1]
    porta = _porta_livre()
    while porta == porta_host:
        porta = _porta_livre()
    cmd = (
        "exec 3<>/dev/tcp/127.0.0.1/%d || exit 11\n"
        "printf 'GET / HTTP/1.0\\r\\n\\r\\n' >&3\n"
        "resposta=$(cat <&3)\n"
        "case \"$resposta\" in *alvo-ok*) ;; *) exit 12 ;; esac\n"
        "if (exec 4<>/dev/tcp/127.0.0.1/%d); then exit 13; fi\n"
        "exit 0\n" % (porta, porta_host)
    )
    try:
        proc = _run(
            qa_shell, cmd, tmp_path,
            REVISOR_QA_ALVOS="%d=%s" % (porta, sock_path))
    finally:
        host.close()
        servidor.shutdown()
        servidor.server_close()
        if em_run:
            shutil.rmtree(base, ignore_errors=True)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)


@precisa_bwrap
@pytest.mark.parametrize("caso", ["porta_zero", "caminho_relativo", "nao_socket"])
def test_revisor_qa_alvos_invalido_exit_1(qa_shell, tmp_path, caso):
    alvo = tmp_path / "alvo.sock"
    if caso == "porta_zero":
        item = "0=%s" % alvo
    elif caso == "caminho_relativo":
        item = "1234=alvo.sock"
    else:
        arquivo = tmp_path / "arquivo.txt"
        arquivo.write_text("nao e socket\n", encoding="utf-8")
        item = "1234=%s" % arquivo
    proc = _run(qa_shell, "true", tmp_path, REVISOR_QA_ALVOS=item)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert "qa-shell: REVISOR_QA_ALVOS inválido: %s" % item in proc.stderr


@precisa_bwrap
def test_alvo_sem_socat_falha_fechado(qa_shell, tmp_path):
    sock_path = tmp_path / "alvo.sock"
    servidor = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    servidor.bind(str(sock_path))
    servidor.listen(1)
    fakebin = tmp_path / "bin-sem-socat"
    fakebin.mkdir()
    for nome in ("bash", "bwrap"):
        caminho = shutil.which(nome)
        assert caminho is not None, nome
        os.symlink(caminho, fakebin / nome)
    porta = _porta_livre()
    try:
        proc = _run(
            qa_shell, "true", tmp_path, PATH=str(fakebin),
            REVISOR_QA_ALVOS="%d=%s" % (porta, sock_path))
    finally:
        servidor.close()
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert "qa-shell: socat ausente para os alvos do QA" in proc.stderr


@precisa_rede
def test_rc_e_stdout_do_comando_preservados(qa_shell, tmp_path):
    proc = _run(
        qa_shell,
        "printf 'saida-qa\\n'; printf 'erro-qa\\n' >&2; exit 7", tmp_path)
    assert proc.returncode == 7, (proc.stdout, proc.stderr)
    assert "saida-qa" in proc.stdout
    assert "erro-qa" in proc.stderr


@precisa_rede
def test_socket_unix_do_host_fora_dos_alvos_fica_inalcancavel(qa_shell, tmp_path):
    """--unshare-net não fecha socket por caminho: o qa-shell mascara os vivos."""
    alvo = tmp_path / "alvo.sock"
    outro = tmp_path / "outro servico.sock"
    servidores = [_ServidorUnix(str(c), _HandlerHTTP) for c in (alvo, outro)]
    for srv in servidores:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    porta = _porta_livre()
    conecta = (
        "python3 -I -c 'import socket,sys\n"
        "s=socket.socket(socket.AF_UNIX)\n"
        "try:\n s.connect(sys.argv[1]); print(\"ABRIU\")\n"
        "except OSError as e:\n print(\"FECHADO\", e.errno)' ")
    cmd = (conecta + "'%s'; " % outro) + (conecta + "'%s'" % alvo)
    try:
        sem_alvo = _run(qa_shell, cmd, tmp_path)
        com_alvo = _run(qa_shell, cmd, tmp_path,
                        REVISOR_QA_ALVOS="%d=%s" % (porta, alvo))
    finally:
        for srv in servidores:
            srv.shutdown()
            srv.server_close()
    assert sem_alvo.returncode == 0, (sem_alvo.stdout, sem_alvo.stderr)
    assert sem_alvo.stdout.split("\n")[:2] == ["FECHADO 111", "FECHADO 111"]
    assert com_alvo.returncode == 0, (com_alvo.stdout, com_alvo.stderr)
    # outro serviço continua fechado; o alvo autorizado não é mascarado
    assert com_alvo.stdout.split("\n")[:2] == ["FECHADO 111", "ABRIU"]


@precisa_bwrap
def test_alvo_sem_servidor_falha_fechado_sem_rodar(qa_shell, tmp_path):
    """Socket que existe mas não aceita conexão não deixa o comando rodar."""
    sock_path = tmp_path / "parado.sock"
    morto = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    morto.bind(str(sock_path))
    morto.close()  # o arquivo fica, sem ninguém escutando
    marca = tmp_path / "rodou"
    porta = _porta_livre()
    proc = _run(qa_shell, "touch '%s'" % marca, tmp_path,
                REVISOR_QA_ALVOS="%d=%s" % (porta, sock_path))
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert "qa-shell: alvo %d sem servidor em %s" % (porta, sock_path) in proc.stderr
    assert not marca.exists()


@precisa_bwrap
@pytest.mark.parametrize("ferramenta", ["readlink", "python3"])
def test_sem_ferramenta_da_mascara_falha_fechado(qa_shell, tmp_path, ferramenta):
    fakebin = tmp_path / "bin-parcial"
    fakebin.mkdir()
    for nome in ("bash", "bwrap", "socat", "readlink", "python3"):
        if nome == ferramenta:
            continue
        caminho = shutil.which(nome)
        assert caminho is not None, nome
        os.symlink(caminho, fakebin / nome)
    proc = _run(qa_shell, "true", tmp_path, PATH=str(fakebin))
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert "qa-shell: %s ausente" % ferramenta in proc.stderr
    assert "não foi possível identificar" not in proc.stderr  # parou na checagem


@precisa_rede
@pytest.mark.parametrize("nome", ["rel.sock", "@rel.sock"])
@pytest.mark.parametrize("muda_cwd", [False, True])
def test_socket_ligado_por_caminho_relativo(qa_shell, tmp_path, muda_cwd, nome):
    """Caminhos relativos, inclusive iniciados por @, são mascarados ou falham fechados."""
    (tmp_path / "srv").mkdir()
    codigo = ("import os,socket,sys,time\ns=socket.socket(socket.AF_UNIX); s.bind(sys.argv[2]); s.listen(4)\n"
              "os.chdir(sys.argv[1]); print('pronto', flush=True); time.sleep(120)")
    destino = tmp_path if muda_cwd else tmp_path / "srv"
    srv = subprocess.Popen(["python3", "-I", "-c", codigo, str(destino), nome], cwd=str(tmp_path / "srv"),
                           stdout=subprocess.PIPE, text=True)
    try:
        assert srv.stdout.readline().strip() == "pronto"
        proc = _run(qa_shell, "python3 -I -c 'import socket,sys\ns=socket.socket(socket.AF_UNIX)\ntry:\n"
                    " s.connect(sys.argv[1]); print(\"ABRIU\")\nexcept OSError as e:\n print(\"FECHADO\", e.errno)' "
                    "'%s'" % (tmp_path / "srv" / nome), tmp_path)
    finally:
        srv.kill()
        srv.wait()
    assert "ABRIU" not in proc.stdout
    if muda_cwd:  # dono saiu do diretório do bind: caminho não resolve
        assert proc.returncode == 1, (proc.stdout, proc.stderr)
        assert "não foi possível identificar os sockets Unix do host" in proc.stderr
    else:
        assert (proc.returncode, proc.stdout.strip()) == (0, "FECHADO 111"), proc.stderr


@precisa_rede
def test_socket_relativo_com_colisao_de_cwd_falha_fechado(qa_shell, tmp_path):
    """Um socket homônimo no cwd atual não pode substituir o inode ligado antes do chdir."""
    (tmp_path / "srv").mkdir()
    codigo = ("import os,socket,sys,time\ns=socket.socket(socket.AF_UNIX); s.bind('rel.sock'); s.listen(4)\n"
              "os.chdir(sys.argv[1]); print('pronto', flush=True); time.sleep(120)")
    servidor_antigo = subprocess.Popen(
        ["python3", "-I", "-c", codigo, str(tmp_path)], cwd=str(tmp_path / "srv"),
        stdout=subprocess.PIPE, text=True)
    colisao = None
    try:
        assert servidor_antigo.stdout.readline().strip() == "pronto"
        (tmp_path / "srv" / "rel.sock").unlink()
        colisao = _ServidorUnix(str(tmp_path / "rel.sock"), _HandlerHTTP)
        threading.Thread(target=colisao.serve_forever, daemon=True).start()
        marca = tmp_path / "comando-executado"
        proc = _run(qa_shell, "touch '%s'" % marca, tmp_path)
    finally:
        servidor_antigo.kill()
        servidor_antigo.wait()
        if colisao:
            colisao.shutdown()
            colisao.server_close()
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert not marca.exists()
    assert "não foi possível identificar os sockets Unix do host" in proc.stderr


@precisa_rede
def test_socket_absoluto_com_arquivo_apagado_nao_trava(qa_shell, tmp_path):
    """Socket vivo cujo arquivo sumiu não é alcançável: o comando roda normalmente."""
    sumido = tmp_path / "sumido.sock"
    s = socket.socket(socket.AF_UNIX)
    try:
        s.bind(str(sumido))
        s.listen(1)
        sumido.unlink()
        proc = _run(qa_shell, "echo rodou", tmp_path)
    finally:
        s.close()
    assert (proc.returncode, proc.stdout.strip()) == (0, "rodou"), proc.stderr


RUN_USER = Path("/run/user/%d" % os.getuid())


@precisa_rede
@pytest.mark.skipif(not os.access(RUN_USER, os.W_OK), reason="/run/user/<uid> indisponivel")
@pytest.mark.parametrize("renomeado", [False, True])
def test_socket_em_run_criado_ou_renomeado_depois_fica_fechado(qa_shell, tmp_path, renomeado):
    """/run vira tmpfs: socket que aparece ali depois da coleta também fica fora."""
    import tempfile, time  # noqa: E401
    d = Path(tempfile.mkdtemp(prefix="qa-run-", dir=RUN_USER))
    s = socket.socket(socket.AF_UNIX)
    try:
        if renomeado:  # vivo na coleta com outro nome; senão nasce depois
            s.bind(str(d / "antes.sock"))
            s.listen(1)
        cmd =("sleep 1; python3 -I -c 'import socket\ntry:\n socket.socket(socket.AF_UNIX).connect"
               "(\"%s\"); print(\"ABRIU\")\nexcept OSError: print(\"FECHADO\")'" % (d / "final.sock"))
        proc = subprocess.Popen([str(qa_shell), cmd], env=_env(), stdout=subprocess.PIPE, text=True)
        time.sleep(0.4)
        if renomeado:
            os.rename(d / "antes.sock", d / "final.sock")
        else:
            s.bind(str(d / "final.sock"))
            s.listen(1)
        saida, _ = proc.communicate(timeout=60)
    finally:
        s.close()
        shutil.rmtree(d, ignore_errors=True)
    assert (proc.returncode, saida.strip()) == (0, "FECHADO")
