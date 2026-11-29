"""Mutantes da rede fechada do QA: cada um precisa derrubar o teste que o protege.

Cada mutante roda numa cópia do repositório (o original não é tocado). Antes,
uma rodada de controle sem mutação precisa passar em cada seleção de testes.
Grava o resultado em out-qa-shell/target/pit-reports/mutations.xml (formato
lido pelo quality gate) e sai 1 se algum mutante sobreviver ou controle falhar.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
SHELL = ["tests/test_qa_shell.py"]
SECC = "bin/qa-seccomp"
WRAP = ["tests/test_wrappers.py", "-k", "qa"]
MUTANTES = {
    "sem_unshare_net": ("bin/qa-shell", "--unshare-net --unshare-pid", "--unshare-pid", SHELL),
    "sem_sonda_backend": ("bin/qa-shell",
                          'if ! timeout 5 socat -u OPEN:/dev/null UNIX-CONNECT:"$_caminho" 2>/dev/null; then',
                          "if false; then", SHELL),
    "ferramenta_ausente_segue": ("bin/qa-shell",
                                 'não pode ser filtrado" >&2\n    exit 1\n  }\ndone',
                                 'não pode ser filtrado" >&2\n  }\ndone', SHELL),
    "run_sem_tmpfs": ("bin/qa-shell", "  isolar_run=(--tmpfs /run)\n", "  isolar_run=(--die-with-parent)\n", SHELL),
    "alvo_run_sem_bind": ("bin/qa-shell", 'isolar_run+=(--bind "$_p" "$_p")', ":", SHELL),
    "claude_sem_prefixo": ("bin/claude-ask", 'qa_env+=(CLAUDE_CODE_SHELL_PREFIX="$qa_shell")', ":", WRAP),
    "prefixo_sem_sonda": ("bin/claude-ask", 'if ! grep -qxF -- "$qa_aprovacao" "$qa_aprovadas" 2>/dev/null; then',
                          "if false; then", WRAP),
    "aprovacao_legada": ("bin/claude-ask", 'qa_aprovacao="execve-v2:$qa_versao"', 'qa_aprovacao="$qa_versao"', WRAP),
    "sonda_sem_execve": ("bin/claude-ask", 'if cat "$qa_trace"/t* 2>/dev/null |', "if true ||", WRAP),
    "sonda_sem_nonce": ("bin/claude-ask", '| grep -F -- "$qa_nonce" ', "", WRAP),
    "sonda_aceita_execve_falho": ("bin/claude-ask", "| grep -Eq '= 0$'; then", "| grep -q .; then", WRAP),
    "registro_gravavel": ("bin/claude-ask", '"$(readlink -f -- "$cwd")"/*|', "/nunca/*|", WRAP),
    "dot_claude_sem_readlink": ("bin/claude-ask", '"$(readlink -m -- "$HOME/.claude")"/*)', '"$HOME/.claude"/*)', WRAP),
    "aprovacoes_gravaveis": ("bin/claude-ask", 'if qa_gravavel "$qa_aprovadas"; then', "if false; then", WRAP),
    "codex_qa_roda":("bin/codex-ask", 'proxy proibido)" >&2\n  exit 75', 'proxy proibido)" >&2\n  true', WRAP),
    "sem_filtro_sem_alvos": ("bin/qa-shell", '  python3 -I "$filtro" bash -c "$cmd"\n  exit $?', '  bash -c "$cmd"\n  exit $?', SHELL),
    "sem_filtro_com_alvos": ("bin/qa-shell", 'python3 -I "$filtro" bash -c "$cmd"\nrc=$?', 'bash -c "$cmd"\nrc=$?', SHELL),
    "connect_sem_supervisor": (SECC, '_se_nr(NR_CONNECT, [_i(RET, RET_NOTIF)])', '_se_nr(NR_CONNECT, [_i(RET, RET_ALLOW)])', SHELL),
    "sem_checagem_netns": (SECC, 'not in _socks_do_netns():', 'in set():', SHELL),
    "dgram_liberado": (SECC, '_erro(errno.EACCES), _i(RET, RET_ALLOW)]', '_i(RET, RET_ALLOW), _i(RET, RET_ALLOW)]', SHELL),
    "ptrace_liberado": (SECC, 'NEGADOS = (101, ', 'NEGADOS = (', SHELL),
    "listener_aninhado": (SECC, '_i(JSET, 8, 0, 1)', '_i(JSET, 0, 0, 1)', SHELL),
    "x32_liberado": (SECC, '_i(JGE, 0x40000000, 0, 1)', '_i(JGE, 0xFFFFFFFF, 0, 1)', SHELL),
    "relativo_no_cwd_errado": (SECC, 'else b"/proc/%d/cwd/" % pid', 'else b""', SHELL),
    "filtro_falho_segue": (SECC, "        except Exception as e:\n            sys.stderr.write(\"qa-seccomp: %s\\n\" % e)\n",
                           "        except Exception as e:\n            sys.stderr.write(\"qa-seccomp: %s\\n\" % e)\n"
                           "            os.execvp(sys.argv[1], sys.argv[1:])\n", SHELL),
    "thread_sem_tgid":(SECC, 'pidfd = libc.syscall(434, tgid, 0)', 'pidfd = libc.syscall(434, pid, 0)', SHELL),
}
IGNORAR = shutil.ignore_patterns(".git", ".planning", "out-*", "__pycache__", "node_modules", ".pytest_cache")


def rodar(raiz: Path, testes: list[str]) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-rf", "-p", "no:cacheprovider", *testes],
                          cwd=raiz, env=env, capture_output=True, text=True, timeout=900)


def resumo(proc: subprocess.CompletedProcess) -> str:
    linhas = proc.stdout.strip().splitlines()
    falhas = [linha.split(" - ")[0] for linha in linhas if linha.startswith("FAILED")]
    return f"{linhas[-1] if linhas else ''} {falhas}"


problemas = []
vivos = []
with tempfile.TemporaryDirectory() as tmp:
    copia = Path(tmp) / "r"
    shutil.copytree(RAIZ, copia, symlinks=True, ignore=IGNORAR)
    for testes in sorted({tuple(m[3]) for m in MUTANTES.values()}):
        proc = rodar(copia, list(testes))
        print("controle", "ok" if proc.returncode == 0 else "FALHOU", " ".join(testes), resumo(proc))
        if proc.returncode != 0:
            problemas.append("controle " + " ".join(testes))
    for nome, (arq, de, para, testes) in MUTANTES.items():
        alvo = copia / arq
        original = alvo.read_text(encoding="utf-8")
        assert original.count(de) == 1, nome
        alvo.write_text(original.replace(de, para), encoding="utf-8")
        try:
            proc = rodar(copia, testes)
        finally:
            alvo.write_text(original, encoding="utf-8")
        print(nome, "morto" if proc.returncode else "VIVO", resumo(proc))
        if not proc.returncode:
            vivos.append(nome)
problemas += vivos
PIT = RAIZ / "out-qa-shell" / "target" / "pit-reports" / "mutations.xml"
PIT.parent.mkdir(parents=True, exist_ok=True)
rep = ET.Element("mutations")
for nome in MUTANTES:
    ET.SubElement(rep, "mutation", {"detected": str(nome not in vivos).lower(), "mutator": nome})
ET.ElementTree(rep).write(PIT, encoding="utf-8", xml_declaration=True)
print(json.dumps({"mutation_score_pct": round(100 * (len(MUTANTES) - len(vivos)) / len(MUTANTES), 1)}))
sys.exit(1 if problemas else 0)
