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
SOCK = "bin/qa-unix-sockets.py"
WRAP = ["tests/test_wrappers.py", "-k", "qa"]
MUTANTES = {
    "sem_unshare_net": ("bin/qa-shell", "--unshare-net --unshare-pid", "--unshare-pid", SHELL),
    "sem_mascara_unix": ("bin/qa-shell", 'mascaras+=(--ro-bind /dev/null "$_real")', ":", SHELL),
    "sem_sonda_backend": ("bin/qa-shell",
                          'if ! timeout 5 socat -u OPEN:/dev/null UNIX-CONNECT:"$_caminho" 2>/dev/null; then',
                          "if false; then", SHELL),
    "ferramenta_ausente_segue": ("bin/qa-shell",
                                 'não podem ser fechados" >&2\n    exit 1\n  }\ndone',
                                 'não podem ser fechados" >&2\n  }\ndone', SHELL),
    "relativo_sem_mascara": (SOCK, "        paths.add(os.fsencode(resolved))", "        pass", SHELL),
    "relativo_nao_resolvido_segue": (SOCK, 'raise RuntimeError("relative socket path cannot be proven")',
                                     "continue", SHELL),
    "relativo_sem_identidade": (SOCK, "if _matches(candidate, vfs_inode, vfs_device):", "if True:", SHELL),
    "arroba_como_abstrato": (SOCK, 'if not name or name[:1] == b"\\0":',
                             'if not name or name[:1] in (b"\\0", b"@"):', SHELL),
    "absoluto_sumido_trava": (SOCK, "            except OSError:\n                continue\n            if stat",
                              "            except OSError:\n                raise\n            if stat", SHELL),
    "run_sem_tmpfs": ("bin/qa-shell", "  isolar_run=(--tmpfs /run)\n", "  isolar_run=(--die-with-parent)\n", SHELL),
    "alvo_run_sem_bind": ("bin/qa-shell", 'isolar_run+=(--bind "$_p" "$_p")', ":", SHELL),
    "falha_do_helper_segue": ("bin/qa-shell", 'if ! wait "$_diag_pid"; then', "if false; then", SHELL),
    "claude_sem_prefixo": ("bin/claude-ask", 'qa_env+=(CLAUDE_CODE_SHELL_PREFIX="$qa_shell")', ":", WRAP),
    "codex_qa_roda": ("bin/codex-ask", 'proxy proibido)" >&2\n  exit 75', 'proxy proibido)" >&2\n  true', WRAP),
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
