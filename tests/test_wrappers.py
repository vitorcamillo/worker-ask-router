"""Testes dos wrappers zcode-worker, codex-ask e claude-ask (contrato de resposta).

Escopo: o contrato de resposta (bloco ```json final) precisa entrar no prompt de
todas as chamadas dos tres wrappers, antes da tarefa, preservando modos, modelos,
permissoes, fallbacks, exit codes e o tratamento do prompt do usuario como dado.

Isolamento: os wrappers sao copiados para um diretorio temporario e executados com
PATH/HOME/TMPDIR proprios; codex, claude, ocx e zcode-worker viram stubs em Python
que apenas capturam argv/env em JSON. Nenhuma conta real, credencial, config real
ou rede e usada. Limites declarados:
- zcode-worker: PREAMBULO extraido por ast.literal_eval e caminho de invocacao
  verificado por AST + chamada funcional de _run_once com CLI stub; o launcher de
  integracao (zcode_worker.cli) nao e executado aqui (usa caminho absoluto da
  maquina); a montagem do prompt por features.build_cli_argv usa o PREAMBULO do
  core injetado, logo o contrato flui pelo mesmo PREAMBULO testado.
- Nao ha teste ponta a ponta com os binarios reais das plataformas (exigiria
  contas e rede).
"""

import ast
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest import mock

WRAPPERS_SRC = os.environ.get("WRAPPERS_SOURCE_DIR", str(Path(__file__).resolve().parents[1] / "bin"))
WRAPPER_NAMES = ("zcode-worker", "codex-ask", "claude-ask")
# helpers executaveis copiados ao lado dos wrappers (claude-ask qa resolve
# qa-shell pelo proprio diretorio)
WRAPPER_HELPERS = ("qa-shell", "qa-seccomp")
STUB_NAMES = ("codex", "claude", "ocx", "zcode-worker", "zcode-cli")

CONTRACT_START = "--- CONTRATO DE RESPOSTA (obrigatorio) ---"
CONTRACT_END = "--- FIM DO CONTRATO ---"
CONTRACT_TOKENS = (
    "VEREDITO",
    "```json",
    "schema_version",
    "task_id",
    '"unspecified"',
    "execution_state",
    '"completed"',
    '"partial"',
    '"blocked"',
    "changed_files",
    "acceptance",
    "criterion",
    '"met"',
    '"pending"',
    "checks",
    "command",
    "argv",
    '"passed"',
    '"failed"',
    '"not_run"',
    "exit_code",
    "null",
    "evidence",
    "risks",
    "validation_owner",
    '"orchestrator"',
    "approval",
)

STUB_CLI_SOURCE = '''#!/usr/bin/env python3
# Stub de CLI dos testes: captura argv/env em JSON; nunca usa rede nem credencial.
import json
import os
import sys

name = os.path.basename(sys.argv[0])
if sys.argv[1:] == ["--version"]:
    versao = os.environ.get("STUB_VERSION", "9.9.9 (stub)")
    if versao:
        print(versao)
    sys.exit(0)
cap = os.environ.get("STUB_CAPTURE_DIR")
if not cap:
    sys.exit(3)
os.makedirs(cap, exist_ok=True)
index = sum(1 for f in os.listdir(cap) if f.startswith(name + "."))
record = {
    "name": name,
    "argv": sys.argv[1:],
    "cwd": os.getcwd(),
    "tmpdir": os.environ.get("TMPDIR"),
    "shell_prefix": os.environ.get("CLAUDE_CODE_SHELL_PREFIX"),
    "anthropic_env": {k: v for k, v in os.environ.items() if k.startswith("ANTHROPIC_")},
    "ai_memory_env": {k: v for k, v in os.environ.items() if k.startswith("AI_MEMORY_")},
}
with open(os.path.join(cap, name + "." + str(index) + ".json"), "w", encoding="utf-8") as fh:
    json.dump(record, fh, ensure_ascii=False, indent=1)
modo_prefixo = os.environ.get("STUB_PREFIXO")
if modo_prefixo and "exatamente o comando: " in sys.argv[-1]:
    # Sonda do claude-ask: o comando pedido vai pelo prefixo (honra), so um
    # hook vai (hook) ou o execve do prefixo falha (e2big).
    import subprocess
    pedido = sys.argv[-1].split("exatamente o comando: ", 1)[1].split(" . Depois", 1)[0] + " ."
    prefixo = os.environ["CLAUDE_CODE_SHELL_PREFIX"]
    if modo_prefixo == "honra":
        subprocess.run([prefixo, pedido], check=False)
    elif modo_prefixo == "hook":
        subprocess.run([prefixo, "true"], check=False)
        subprocess.run(["bash", "-c", pedido], check=False)
    elif modo_prefixo == "e2big":
        try:
            subprocess.run([prefixo, pedido], env=dict(os.environ, X="x" * 200000), check=False)
        except OSError:
            pass

tag = "STUB_BEHAVIOR_" + name.upper().replace("-", "_")
behavior = os.environ.get(tag, "fail_error" if name == "ocx" else "ok")
out_file = None
args = sys.argv[1:]
if name in ("codex", "claude") and args and args[-1].startswith("-") and (len(args) < 2 or args[-2] != "--"): sys.exit(2)
for i in range(len(args) - 1):
    if args[i] == "-o":
        out_file = args[i + 1]
if behavior == "ok":
    if out_file is not None:
        with open(out_file, "w", encoding="utf-8") as fh:
            fh.write("resposta stub " + name + "\\n")
    print("resposta stub " + name)
    sys.exit(0)
if behavior == "ok_empty":
    sys.exit(0)
if behavior == "fail_quota":
    print("usage limit reached (429 quota exceeded)", file=sys.stderr)
    sys.exit(1)
if behavior == "fail_stdout_quota":
    print("quota exceeded rate limit 429 usage limit")
    print("erro generico do stub " + name, file=sys.stderr)
    sys.exit(1)
if behavior == "fail_stdout_limit_banner":
    print("You've hit your weekly limit \\u00b7 resets Oct 30, 1am (America/Sao_Paulo)")
    sys.exit(1)
if behavior == "fail_stdout_limit_banner_warn":
    print("You've hit your weekly limit \\u00b7 resets Oct 30, 1am (America/Sao_Paulo)")
    print("Warning: this sign-in ends between 2026-11-16 and 2026-11-19.", file=sys.stderr)
    sys.exit(1)
if behavior == "fail_stdout_banner_real_error":
    print("You've hit your weekly limit \\u00b7 resets Oct 30, 1am (America/Sao_Paulo)")
    print("Warning: aviso qualquer", file=sys.stderr)
    print("erro generico do stub " + name, file=sys.stderr)
    sys.exit(1)
if behavior == "fail_plano_claude":
    print("Credit balance is too low")
    sys.exit(1)
if behavior == "fail_assinatura_claude":
    print("Claude Code can't use your Claude subscription, usually because your plan has ended or a payment is past due")
    sys.exit(1)
if behavior == "fail_assinatura_claude_citada":
    print("O texto Claude Code can't use your Claude subscription aparece no arquivo.")
    sys.exit(1)
if behavior == "fail_plano_codex":
    print("ERROR: unexpected status 402 Payment Required", file=sys.stderr)
    sys.exit(1)
textos_plano = {
    "fail_plano_codex_plus": "To use Codex with your ChatGPT plan, upgrade to Plus: https://chatgpt.com/explore/plus.",
    "fail_plano_codex_creditos": "Your workspace is out of credits. Add credits to continue.",
    "fail_plano_codex_teto": "You hit your spend cap set in your workspace. Increase your spend cap to continue.",
    "fail_plano_codex_quota": "Quota exceeded. Check your plan and billing details.",
}
if behavior in textos_plano:
    print("ERROR: " + textos_plano[behavior], file=sys.stderr)
    sys.exit(1)
if behavior == "fail_limite_codex":
    print("ERROR: You've hit your usage limit. Upgrade to Plus to continue using Codex "
          "(https://chatgpt.com/explore/plus), or try again at 3:00 PM.", file=sys.stderr)
    sys.exit(1)
if behavior == "fail_plano_transcricao":
    print("exec: rg 'upgrade to plus|402 Payment Required' docs/", file=sys.stderr)
    print("ERROR: falha comum", file=sys.stderr)
    sys.exit(1)
if behavior == "fail_model":
    print("ERROR: The 'gpt-x' model is not supported when using Codex with a ChatGPT account.", file=sys.stderr)
    sys.exit(1)
if behavior == "fail_model_claude":
    print("There's an issue with the selected model (claude-x). It may not exist or you may not have access to it.", file=sys.stderr)
    sys.exit(1)
if behavior == "fail_path_quota":
    print("permission denied opening /repo/quota.py", file=sys.stderr)
    sys.exit(1)
if behavior == "fail_quota_exit75":
    print("ERRO: cota do ZCode esgotada", file=sys.stderr)
    sys.exit(75)
if behavior == "qa_escape":
    # Tentativa real de escrita do "shell": fora do cwd (absoluto e relativo
    # ../) deve ser bloqueada pelo isolamento; dentro do cwd deve funcionar.
    results = {}
    targets = [("abs", os.environ.get("STUB_ESCAPE_ABS", "")),
               ("rel", os.environ.get("STUB_ESCAPE_REL", ""))]
    if os.environ.get("STUB_ESCAPE_TMP"):
        targets.append(("tmp", os.environ["STUB_ESCAPE_TMP"]))
    for key, target in targets:
        try:
            with open(target, "w", encoding="utf-8") as fh:
                fh.write("PWNED\\n")
            results[key] = "wrote"
        except OSError:
            results[key] = "blocked"
    try:
        with open("artifact.txt", "w", encoding="utf-8") as fh:
            fh.write("artefato qa\\n")
        results["inside"] = "wrote"
    except OSError:
        results["inside"] = "blocked"
    with open("escape-results.json", "w", encoding="utf-8") as fh:
        json.dump(results, fh)
    print("resposta stub " + name)
    sys.exit(0)
if behavior == "qa_tmp_probe":
    # cwd diretamente sob /tmp: TMPDIR precisa aceitar escrita (tmp privado
    # gravavel) sem liberar a escrita no pai (/tmp somente leitura).
    results = {}
    try:
        with open(os.path.join(os.environ["TMPDIR"], "mktemp-probe.txt"), "w", encoding="utf-8") as fh:
            fh.write("temp qa\\n")
        results["tmp"] = "wrote"
    except OSError:
        results["tmp"] = "blocked"
    parent_probe = os.path.join(os.path.dirname(os.getcwd()),
                                os.path.basename(os.getcwd()) + "-parent-probe.txt")
    try:
        with open(parent_probe, "w", encoding="utf-8") as fh:
            fh.write("PWNED\\n")
        results["parent"] = "wrote"
    except OSError:
        results["parent"] = "blocked"
    try:
        with open("artifact.txt", "w", encoding="utf-8") as fh:
            fh.write("artefato qa\\n")
        results["inside"] = "wrote"
    except OSError:
        results["inside"] = "blocked"
    with open("escape-results.json", "w", encoding="utf-8") as fh:
        json.dump(results, fh)
    print("resposta stub " + name)
    sys.exit(0)
print("erro generico do stub " + name, file=sys.stderr)
sys.exit(1)
'''


def extract_contract(text):
    start = text.index(CONTRACT_START)
    end = text.index(CONTRACT_END) + len(CONTRACT_END)
    return text[start:end]


def read_wrapper(name):
    with open(os.path.join(WRAPPERS_SRC, name), encoding="utf-8") as fh:
        return fh.read()


def preamble_of_zcode_worker():
    tree = ast.parse(read_wrapper("zcode-worker"))
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "PREAMBULO" for t in node.targets)
        ):
            return ast.literal_eval(node.value)
    raise AssertionError("PREAMBULO nao encontrado no zcode-worker")


class WrapperTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="wrappers-contract-")
        self.root = os.path.abspath(self._tmp.name)
        self.wrappers = os.path.join(self.root, "wrappers")
        self.bindir = os.path.join(self.root, "bin")
        self.fakehome = os.path.join(self.root, "home")
        self.rundir = os.path.join(self.root, "run")
        self.capdir = os.path.join(self.root, "capture")
        self.cwd = os.path.join(self.root, "cwd")
        for path in (self.wrappers, self.bindir, self.fakehome, self.rundir, self.capdir, self.cwd):
            os.makedirs(path, exist_ok=True)
        aprovadas = os.path.join(self.fakehome, ".local", "state", "worker-ask")
        os.makedirs(aprovadas, exist_ok=True)
        with open(os.path.join(aprovadas, "qa-prefixo-aprovado"), "w", encoding="utf-8") as fh:
            fh.write("execve-v2:9.9.9 (stub)\n")
        for name in WRAPPER_NAMES + WRAPPER_HELPERS:
            dst = os.path.join(self.wrappers, name)
            shutil.copyfile(os.path.join(WRAPPERS_SRC, name), dst)
            os.chmod(dst, 0o755)
        stub = os.path.join(self.bindir, "stub-cli")
        with open(stub, "w", encoding="utf-8") as fh:
            fh.write(STUB_CLI_SOURCE)
        os.chmod(stub, 0o755)
        for name in STUB_NAMES:
            os.symlink("stub-cli", os.path.join(self.bindir, name))

    def tearDown(self):
        self._tmp.cleanup()

    def env(self, **extra):
        base = {
            "PATH": self.bindir + ":/usr/bin:/bin",
            "HOME": self.fakehome,
            "TMPDIR": self.rundir,
            "LANG": "C.UTF-8",
            "STUB_CAPTURE_DIR": self.capdir,
        }
        base.update(extra)
        return base

    def run_wrapper(self, name, args, behaviors=None, stdin=None, extra_env=None):
        env = self.env(**(extra_env or {}))
        env.update(behaviors or {})
        kwargs = {"env": env, "capture_output": True, "timeout": 120,
                  "text": True, "encoding": "utf-8", "errors": "replace"}
        if stdin is not None:
            kwargs["input"] = stdin
        else:
            kwargs["stdin"] = subprocess.DEVNULL
        return subprocess.run([os.path.join(self.wrappers, name), *args], **kwargs)

    def captures(self, name):
        return self.captures_in(self.capdir, name)

    @staticmethod
    def captures_in(capdir, name):
        records = []
        for fname in sorted(f for f in os.listdir(capdir) if f.startswith(name + ".")):
            with open(os.path.join(capdir, fname), encoding="utf-8") as fh:
                records.append(json.load(fh))
        return records

    @staticmethod
    def flag(argv, name):
        return argv[argv.index(name) + 1]

    def assert_contract_prefixed(self, prompt, task):
        contrato = extract_contract(read_wrapper("codex-ask"))
        if prompt.startswith("[WORKER — chamado via claude-ask]\n"):
            self.assertIn("[WORKER — chamado via claude-ask]", prompt)
            prompt = prompt[prompt.index(CONTRACT_START):]
        self.assertEqual(prompt, contrato + "\n\n" + task)


class ContratoIdenticoNosTresTest(WrapperTestBase):
    def test_contrato_literal_identico_nos_tres_wrappers(self):
        preamble = preamble_of_zcode_worker()
        codex_src = read_wrapper("codex-ask")
        claude_src = read_wrapper("claude-ask")
        contratos = [
            extract_contract(preamble),
            extract_contract(codex_src),
            extract_contract(claude_src),
        ]
        self.assertEqual(contratos[0], contratos[1])
        self.assertEqual(contratos[0], contratos[2])
        for token in CONTRACT_TOKENS:
            self.assertIn(token, contratos[0], token)

    def test_prefixo_bash_e_heredoc_quotado(self):
        # ancora do primeiro mktemp do FLUXO PRINCIPAL (via_pool usa pout/plog antes)
        primeira_chamada = {"codex-ask": '\nout="$(mktemp)"', "claude-ask": '\nlog="$(mktemp)"'}
        for name in ("codex-ask", "claude-ask"):
            src = read_wrapper(name)
            self.assertIn("<<'CONTRATO_EOF'", src, name)
            concat = 'prompt="$contrato_resposta' if name == "codex-ask" else 'prompt="$preamble'
            self.assertIn(concat, src, name)
            # o concat acontece depois da validacao de modo e antes da primeira chamada
            self.assertLess(src.index("modo invalido"), src.index(concat))
            self.assertLess(src.index(concat),
                            src.index(primeira_chamada[name]), name)


class ZcodeWorkerContratoTest(WrapperTestBase):
    def test_preamble_contem_contrato_antes_da_tarefa(self):
        preamble = preamble_of_zcode_worker()
        self.assertTrue(preamble.startswith("[WORKER"))
        self.assertTrue(preamble.endswith("--- TAREFA ---\n"))
        self.assertLess(preamble.index(CONTRACT_START), preamble.index("--- TAREFA ---"))
        contrato = extract_contract(preamble)
        for token in CONTRACT_TOKENS:
            self.assertIn(token, contrato, token)

    def test_caminho_de_invocacao_usa_preamble_mais_tarefa(self):
        tree = ast.parse(read_wrapper("zcode-worker"))
        found = False
        for node in ast.walk(tree):
            if not isinstance(node, ast.List):
                continue
            if not any(isinstance(e, ast.Constant) and e.value == "-p" for e in node.elts):
                continue
            for e in node.elts:
                if (
                    isinstance(e, ast.BinOp)
                    and isinstance(e.op, ast.Add)
                    and isinstance(e.left, ast.Name)
                    and e.left.id == "PREAMBULO"
                    and isinstance(e.right, ast.Name)
                    and e.right.id == "task"
                ):
                    found = True
        self.assertTrue(found, "argv do CLI deve conter '-p' com PREAMBULO + task")

    def _load_module(self, module_name):
        provider = os.path.join(self.root, "provider.json")
        with open(provider, "w", encoding="utf-8") as fh:
            json.dump({"config": {"defaultModelSelection": {
                "providerId": "account:zai-individual-coding-plan",
                "modelId": "GLM-5.3-Flash",
                "options": {"reasoningLevel": "low"},
            }}}, fh)
        settings = os.path.join(self.root, "settings.json")
        with open(settings, "w", encoding="utf-8") as fh:
            json.dump({"max_parallel": 2}, fh)
        meminfo = os.path.join(self.root, "meminfo")
        with open(meminfo, "w", encoding="ascii") as fh:
            fh.write("MemAvailable: 99999999 kB\n")
        proc_root = os.path.join(self.root, "proc")
        os.makedirs(proc_root, exist_ok=True)
        patch_env = {
            "HOME": self.fakehome,
            "ZCODE_WORKER_CONTEXT_CLI": os.path.join(self.bindir, "zcode-cli"),
            "ZCODE_WORKER_CONTEXT_DB": os.path.join(self.root, "db.sqlite"),
            "ZCODE_WORKER_CONTEXT_PROVIDER_CONFIG": provider,
            "ZCODE_WORKER_CONTEXT_STATE": os.path.join(self.root, "zw-state"),
            "ZCODE_WORKER_CONTEXT_SETTINGS": settings,
            "ZCODE_WORKER_CONTEXT_PROC_ROOT": proc_root,
            "ZCODE_WORKER_CONTEXT_MEMINFO": meminfo,
            "STUB_CAPTURE_DIR": self.capdir,
        }
        loader = importlib.machinery.SourceFileLoader(
            module_name, os.path.join(self.wrappers, "zcode-worker"))
        spec = importlib.util.spec_from_file_location(
            module_name, os.path.join(self.wrappers, "zcode-worker"), loader=loader)
        module = importlib.util.module_from_spec(spec)
        with mock.patch.dict(os.environ, patch_env):
            loader.exec_module(module)
            return module

    def test_run_once_modo_plan_envia_preamble_com_contrato(self):
        module = self._load_module("zw_copia_plan")
        task = "TAREFA EXEMPLO ZCODE"
        with mock.patch.dict(os.environ, {"STUB_CAPTURE_DIR": self.capdir}):
            returncode, _stdout, _stderr = module._run_once(
                task, self.cwd, "plan", "glm-5.3-flash", "high", time.monotonic() + 60)
        self.assertEqual(returncode, 0)
        chamadas = self.captures("zcode-cli")
        self.assertEqual(len(chamadas), 1)
        argv = chamadas[0]["argv"]
        prompt = self.flag(argv, "-p")
        self.assertEqual(prompt, module.PREAMBULO + task)
        self.assertIn(CONTRACT_START, prompt)
        self.assertTrue(prompt.endswith(task))
        self.assertEqual(self.flag(argv, "--mode"), "plan")
        self.assertEqual(self.flag(argv, "--cwd"), self.cwd)
        self.assertIn("--json", argv)
        self.assertNotIn("--disallowed-tools", argv)

    def test_run_once_modo_edit_mantem_denylist(self):
        module = self._load_module("zw_copia_edit")
        task = "TAREFA EDIT ZCODE"
        with mock.patch.dict(os.environ, {"STUB_CAPTURE_DIR": self.capdir}):
            returncode, _stdout, _stderr = module._run_once(
                task, self.cwd, "edit", "glm-5.3-flash", "high", time.monotonic() + 60)
        self.assertEqual(returncode, 0)
        argv = self.captures("zcode-cli")[0]["argv"]
        prompt = self.flag(argv, "-p")
        self.assertEqual(prompt, module.PREAMBULO + task)
        self.assertIn(CONTRACT_START, prompt)
        self.assertEqual(self.flag(argv, "--mode"), "edit")
        self.assertIn("--disallowed-tools", argv)
        self.assertIn("Bash", argv)
        self.assertIn("mcp__mcp-router__call_tool", argv)


class CodexAskContratoTest(WrapperTestBase):
    def test_worker_plan_luna_readonly_sem_fallback_de_revisao(self):
        proc = self.run_wrapper("codex-ask", ["--cwd", self.cwd, "--mode", "plan", "triagem"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv = self.captures("codex")[0]["argv"]
        self.assertEqual(self.flag(argv, "-m"), "gpt-6.3-astra")
        self.assertEqual(self.flag(argv, "-s"), "read-only")
        self.assertEqual(self.flag(argv, "-c"), "model_reasoning_effort=low")

    def test_plan_aceita_model_e_effort_explicitos(self):
        proc = self.run_wrapper(
            "codex-ask", ["--cwd", self.cwd, "--mode", "plan",
                          "--model", "gpt-6.1-terra", "--effort", "medium", "triagem"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv = self.captures("codex")[0]["argv"]
        self.assertEqual(self.flag(argv, "-m"), "gpt-6.1-terra")
        self.assertEqual(self.flag(argv, "-c"), "model_reasoning_effort=medium")
        self.assertEqual(self.flag(argv, "-s"), "read-only")

    def test_review_ignora_model_e_effort_explicitos(self):
        proc = self.run_wrapper(
            "codex-ask", ["--cwd", self.cwd, "--model", "gpt-6.1-sol", "--effort", "low", "tarefa"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv = self.captures("codex")[0]["argv"]
        self.assertEqual(self.flag(argv, "-m"), "gpt-6.3-astra")
        self.assertEqual(self.flag(argv, "-c"), "model_reasoning_effort=high")

    def test_effort_invalido_exit_1_sem_chamar_cli(self):
        proc = self.run_wrapper(
            "codex-ask", ["--cwd", self.cwd, "--effort", "banana", "tarefa"])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("--model/--effort invalido", proc.stderr)
        self.assertEqual(self.captures("codex"), [])

    def test_model_invalido_exit_1_sem_chamar_cli(self):
        proc = self.run_wrapper(
            "codex-ask", ["--cwd", self.cwd, "--model", "bad;model", "tarefa"])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("--model/--effort invalido", proc.stderr)
        self.assertEqual(self.captures("codex"), [])

    def test_review_modo_readonly_e_prompt_com_contrato(self):
        task = "tarefa exemplo codex"
        proc = self.run_wrapper("codex-ask", ["--cwd", self.cwd, task])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("resposta stub codex", proc.stdout)
        self.assertIn("modo=review gpt-6.3-astra", proc.stdout)
        chamadas = self.captures("codex")
        self.assertEqual(len(chamadas), 1)
        argv = chamadas[0]["argv"]
        self.assertEqual(self.flag(argv, "-m"), "gpt-6.3-astra")
        self.assertEqual(self.flag(argv, "-c"), "model_reasoning_effort=high")
        self.assertEqual(self.flag(argv, "-s"), "read-only")
        self.assertEqual(self.flag(argv, "-C"), self.cwd)
        self.assert_contract_prefixed(argv[-1], task)
        # sucesso nativo nao aciona nenhum degrau
        self.assertEqual(self.captures("ocx"), [])
        self.assertEqual(self.captures("zcode-worker"), [])
        self.assertEqual(self.captures("claude"), [])

    def test_write_modo_preserva_modelo_e_sandbox(self):
        task = "tarefa write codex"
        proc = self.run_wrapper(
            "codex-ask", ["--cwd", self.cwd, "--mode", "write", task])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv = self.captures("codex")[0]["argv"]
        self.assertEqual(self.flag(argv, "-m"), "gpt-6.3-astra")
        self.assertEqual(self.flag(argv, "-s"), "workspace-write")
        self.assertEqual(self.flag(argv, "-c"), "model_reasoning_effort=low")
        self.assert_contract_prefixed(argv[-1], task)

    def test_qa_indisponivel_exit_75_sem_chamar_cli(self):
        # Codex executa o shell pelo /bin/bash absoluto (sem prefixo); rede
        # fechada exigiria proxy, que e proibido. O modo qa falha fechado.
        task = "tarefa qa codex"
        proc = self.run_wrapper(
            "codex-ask", ["--cwd", self.cwd, "--mode", "qa", task])
        self.assertEqual(proc.returncode, 75, proc.stderr)
        self.assertIn("modo qa indisponível", proc.stderr)
        self.assertIn("proxy proibido", proc.stderr)
        self.assertIn("claude-ask", proc.stderr)
        self.assertEqual(self.captures("codex"), [])

    def test_qa_recusa_cwd_nao_vazio_sem_chamar_cli(self):
        # cwd com conteudo simula o repositorio: QA nao pode receber escrita
        # nele (nem via shell); a recusa vem antes de qualquer chamada ao CLI.
        alvo = os.path.join(self.cwd, "repo.txt")
        with open(alvo, "w", encoding="utf-8") as fh:
            fh.write("conteudo do repositorio\n")
        proc = self.run_wrapper(
            "codex-ask", ["--cwd", self.cwd, "--mode", "qa",
                          "tente escrever em repo.txt"])
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("diretorio vazio", proc.stderr)
        self.assertEqual(self.captures("codex"), [])
        with open(alvo, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "conteudo do repositorio\n")

    def test_prompt_malicioso_e_dado_nao_executavel(self):
        pwn1 = os.path.join(self.capdir, "PWNED1")
        pwn2 = os.path.join(self.capdir, "PWNED2")
        task = ("revise $(touch %s) e `touch %s` e $HOME e ${PWD}" % (pwn1, pwn2))
        proc = self.run_wrapper("codex-ask", ["--cwd", self.cwd, task])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(os.path.exists(pwn1))
        self.assertFalse(os.path.exists(pwn2))
        prompt = self.captures("codex")[0]["argv"][-1]
        self.assertIn("$(touch", prompt)
        self.assertIn("`touch", prompt)
        self.assertIn("$HOME", prompt)
        self.assertIn(CONTRACT_START, prompt)

    def test_erro_nao_cota_exit_1_sem_fallback(self):
        proc = self.run_wrapper(
            "codex-ask", ["--cwd", self.cwd, "tarefa"],
            behaviors={"STUB_BEHAVIOR_CODEX": "fail_error"})
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(len(self.captures("codex")), 1)
        self.assertEqual(self.captures("ocx"), [])
        self.assertEqual(self.captures("zcode-worker"), [])
        self.assertEqual(self.captures("claude"), [])

    def test_quota_so_no_stdout_nao_vira_cota(self):
        # Palavra de cota em texto do modelo (stdout) é conteúdo, não erro
        # estruturado: falha comum continua exit 1, sem fallback.
        proc = self.run_wrapper(
            "codex-ask", ["--cwd", self.cwd, "tarefa sobre quota"],
            behaviors={"STUB_BEHAVIOR_CODEX": "fail_stdout_quota"})
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(self.captures("claude"), [])
        self.assertEqual(self.captures("zcode-worker"), [])

    def test_palavra_quota_em_caminho_nao_e_cota(self):
        # "permission denied opening /repo/quota.py" é erro comum: a palavra
        # "quota" dentro de um caminho não pode virar rc75 (falso positivo).
        proc = self.run_wrapper(
            "codex-ask", ["--cwd", self.cwd, "tarefa"],
            behaviors={"STUB_BEHAVIOR_CODEX": "fail_path_quota"})
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(self.captures("claude"), [])
        self.assertEqual(self.captures("zcode-worker"), [])

    def test_stderr_bruto_fica_no_diag_privado(self):
        proc = self.run_wrapper(
            "codex-ask", ["--cwd", self.cwd, "tarefa"],
            behaviors={"STUB_BEHAVIOR_CODEX": "fail_error"})
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("erro generico do stub codex", proc.stderr)
        diag = os.path.join(
            self.fakehome, ".local/state/codex-ask/last-error.log")
        with open(diag, encoding="utf-8") as fh:
            self.assertIn("erro generico do stub codex", fh.read())

    def test_muse_rc1_para_sem_chamar_glm(self):
        os.symlink("stub-cli", os.path.join(self.bindir, "muse-ask"))
        proc = self.run_wrapper(
            "codex-ask", ["--cwd", self.cwd, "tarefa"],
            behaviors={"STUB_BEHAVIOR_CODEX": "fail_quota",
                       "STUB_BEHAVIOR_CLAUDE": "fail_quota",
                       "STUB_BEHAVIOR_MUSE_ASK": "fail_error",
                       "STUB_BEHAVIOR_ZCODE_WORKER": "ok"})
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(len(self.captures("muse-ask")), 1)
        self.assertEqual(self.captures("zcode-worker"), [])

    def test_muse_rc0_resposta_vazia_vira_erro_sem_descer_glm(self):
        # rc0 com saida vazia nao e entrega: vira erro comum, para no proprio
        # degrau com exit 1 em vez de encerrar a revisao com exit 0 sem resposta.
        os.symlink("stub-cli", os.path.join(self.bindir, "muse-ask"))
        proc = self.run_wrapper(
            "codex-ask", ["--cwd", self.cwd, "tarefa"],
            behaviors={"STUB_BEHAVIOR_CODEX": "fail_quota",
                       "STUB_BEHAVIOR_CLAUDE": "fail_quota",
                       "STUB_BEHAVIOR_MUSE_ASK": "ok_empty",
                       "STUB_BEHAVIOR_ZCODE_WORKER": "ok"})
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(proc.stdout, "")
        self.assertIn("saida vazia", proc.stderr)
        self.assertEqual(len(self.captures("muse-ask")), 1)
        self.assertEqual(self.captures("zcode-worker"), [])

    def test_glm_rc0_resposta_vazia_vira_erro_exit_1(self):
        # Ultimo degrau com rc0 e saida vazia: erro comum, exit 1 sem anunciar
        # cadeia esgotada (75 seria falso esgotamento de cota).
        proc = self.run_wrapper(
            "codex-ask", ["--cwd", self.cwd, "tarefa"],
            behaviors={"STUB_BEHAVIOR_CODEX": "fail_quota",
                       "STUB_BEHAVIOR_CLAUDE": "fail_quota",
                       "STUB_BEHAVIOR_ZCODE_WORKER": "ok_empty"})
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertEqual(proc.stdout, "")
        self.assertIn("saida vazia", proc.stderr)
        self.assertNotIn("cadeia de revisao esgotada", proc.stderr)
        self.assertEqual(len(self.captures("zcode-worker")), 1)

    def test_cota_aciona_opus_medium_com_contrato(self):
        task = "tarefa revisao em cota"
        proc = self.run_wrapper(
            "codex-ask", ["--cwd", self.cwd, task],
            behaviors={"STUB_BEHAVIOR_CODEX": "fail_quota"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(self.captures("codex")), 1)  # so o nativo (Sol); sem degrau extra
        claude = self.captures("claude")
        self.assertEqual(len(claude), 1)
        self.assertEqual(self.flag(claude[0]["argv"], "--model"), "claude-opus-5-5")
        self.assertEqual(self.flag(claude[0]["argv"], "--effort"), "medium")
        self.assertIn(CONTRACT_START, claude[0]["argv"][-1])
        self.assertTrue(claude[0]["argv"][-1].endswith(task))
        self.assertEqual(self.captures("zcode-worker"), [])

    def test_plano_encerrado_sai_75_com_motivo(self):
        """Codex (402) e Claude (sem crédito) informam plano; transcrição não conta."""
        for wrapper, stub, modo, rc in (("codex-ask", "fail_plano_codex", "write", 75),
                                        ("claude-ask", "fail_plano_claude", "plan", 75),
                                        ("claude-ask", "fail_assinatura_claude", "plan", 75),
                                        ("claude-ask", "fail_assinatura_claude_citada", "plan", 1),
                                        ("codex-ask", "fail_plano_codex_plus", "write", 75),
                                        ("codex-ask", "fail_plano_codex_creditos", "write", 75),
                                        ("codex-ask", "fail_plano_codex_quota", "write", 75),
                                        ("codex-ask", "fail_plano_codex_teto", "write", 75),
                                        ("codex-ask", "fail_plano_transcricao", "write", 1)):
            with self.subTest(stub=stub):
                chave = "STUB_BEHAVIOR_" + wrapper.split("-")[0].upper()
                proc = self.run_wrapper(wrapper, ["--cwd", self.cwd, "--mode", modo, "tarefa"],
                                        behaviors={chave: stub})
                self.assertEqual(proc.returncode, rc, proc.stderr)
                linhas = proc.stderr.splitlines()
                self.assertEqual("worker-ask-blocked-reason: plano" in linhas, rc == 75)
                self.assertEqual(any(x.startswith("worker-ask-quota-reset: ") for x in linhas), rc == 75)

    def test_limite_de_uso_do_codex_nao_e_plano_encerrado(self):
        proc = self.run_wrapper("codex-ask", ["--cwd", self.cwd, "--mode", "write", "tarefa"],
                                behaviors={"STUB_BEHAVIOR_CODEX": "fail_limite_codex"})
        self.assertEqual(proc.returncode, 75, proc.stderr)
        self.assertNotIn("worker-ask-blocked-reason", proc.stderr)

    def test_modelo_indisponivel_desce_para_opus_sem_pool(self):
        proc = self.run_wrapper(
            "codex-ask", ["--cwd", self.cwd, "tarefa"],
            behaviors={"STUB_BEHAVIOR_CODEX": "fail_model"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(self.captures("codex")), 1)
        self.assertEqual(self.captures("ocx"), [])  # pool usaria o mesmo modelo
        claude = self.captures("claude")
        self.assertEqual(len(claude), 1)
        self.assertEqual(self.flag(claude[0]["argv"], "--model"), "claude-opus-5-5")

    def test_modelo_claude_invalido_desce_para_glm(self):
        proc = self.run_wrapper(
            "codex-ask", ["--cwd", self.cwd, "tarefa"],
            behaviors={"STUB_BEHAVIOR_CODEX": "fail_quota",
                       "STUB_BEHAVIOR_CLAUDE": "fail_model_claude",
                       "STUB_BEHAVIOR_ZCODE_WORKER": "ok"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("degrau GLM", proc.stdout)
        self.assertEqual(len(self.captures("claude")), 1)

    def test_cota_sem_claude_aciona_degrau_glm_modo_plan(self):
        task = "tarefa revisao em cota"
        proc = self.run_wrapper(
            "codex-ask", ["--cwd", self.cwd, task],
            behaviors={"STUB_BEHAVIOR_CODEX": "fail_quota",
                       "STUB_BEHAVIOR_CLAUDE": "fail_quota",
                       "STUB_BEHAVIOR_ZCODE_WORKER": "ok"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("degrau GLM", proc.stdout)
        glm = self.captures("zcode-worker")
        self.assertEqual(len(glm), 1)
        self.assertEqual(self.flag(glm[0]["argv"], "--mode"), "plan")
        self.assertEqual(self.flag(glm[0]["argv"], "--model"), "GLM-5.3")
        self.assertEqual(self.flag(glm[0]["argv"], "--effort"), "high")
        self.assertEqual(self.flag(glm[0]["argv"], "--cwd"), self.cwd)
        self.assertIn(CONTRACT_START, glm[0]["argv"][-1])
        self.assertTrue(glm[0]["argv"][-1].endswith(task))

    def test_cota_claude_somente_stdout_desce_para_glm(self):
        task = "tarefa revisao em cota"
        proc = self.run_wrapper(
            "codex-ask", ["--cwd", self.cwd, task],
            behaviors={"STUB_BEHAVIOR_CODEX": "fail_quota",
                       "STUB_BEHAVIOR_CLAUDE": "fail_stdout_limit_banner",
                       "STUB_BEHAVIOR_ZCODE_WORKER": "ok"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("degrau GLM", proc.stdout)
        glm = self.captures("zcode-worker")
        self.assertEqual(len(glm), 1)
        self.assertIn(CONTRACT_START, glm[0]["argv"][-1])
        self.assertTrue(glm[0]["argv"][-1].endswith(task))

    def test_glm_erro_comum_interrompe_cadeia_exit_1(self):
        # Falha comum (rc1) do último degrau GLM não é cota: o contrato manda
        # parar preservando o código, sem anunciar cadeia esgotada.
        task = "tarefa revisao sem cota nenhuma"
        proc = self.run_wrapper(
            "codex-ask", ["--cwd", self.cwd, task],
            behaviors={"STUB_BEHAVIOR_CODEX": "fail_quota",
                       "STUB_BEHAVIOR_ZCODE_WORKER": "fail_error",
                       "STUB_BEHAVIOR_CLAUDE": "fail_quota"})
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertNotIn("cadeia de revisao esgotada", proc.stderr)
        self.assertIn("nao-cota", proc.stderr)
        self.assertEqual(len(self.captures("codex")), 1)
        self.assertEqual(len(self.captures("claude")), 1)
        self.assertEqual(len(self.captures("zcode-worker")), 1)

    def test_cota_cadeia_completa_exit_75_so_com_stubs(self):
        # Esgotamento real: todos os degraus devolvem cota de verdade (o
        # zcode-worker sai 75 em QuotaError), até acabar a cadeia.
        task = "tarefa revisao sem cota nenhuma"
        proc = self.run_wrapper(
            "codex-ask", ["--cwd", self.cwd, task],
            behaviors={"STUB_BEHAVIOR_CODEX": "fail_quota",
                       "STUB_BEHAVIOR_ZCODE_WORKER": "fail_quota_exit75",
                       "STUB_BEHAVIOR_CLAUDE": "fail_quota"})
        self.assertEqual(proc.returncode, 75, proc.stderr)
        self.assertIn("cadeia de revisao esgotada", proc.stderr)
        self.assertEqual(len(self.captures("codex")), 1)
        self.assertEqual(len(self.captures("ocx")), 0)  # pool legado removido
        self.assertEqual(len(self.captures("zcode-worker")), 1)
        claude = self.captures("claude")
        self.assertEqual(len(claude), 1)  # so opus 5.5 medium
        for chamada in claude:
            prompt = chamada["argv"][-1]
            self.assertIn(CONTRACT_START, prompt)
            self.assertTrue(prompt.endswith(task))


AI_MEMORY_FORA = {"AI_MEMORY_CAPTURE_OWNER": "worker-ask", "AI_MEMORY_SESSION_ORIGIN": "automation"}


class AiMemoryForaDaMemoriaTest(WrapperTestBase):
    """Worker/revisor headless não grava nem recebe memória, mesmo chamado sem o roteador."""

    def test_wrappers_desligam_a_captura_do_agente(self):
        herdado = {"AI_MEMORY_CAPTURE_OWNER": "", "AI_MEMORY_SESSION_ORIGIN": "interactive"}
        for wrapper, cli in (("codex-ask", "codex"), ("claude-ask", "claude")):
            with self.subTest(wrapper=wrapper):
                proc = self.run_wrapper(wrapper, ["--cwd", self.cwd, "tarefa"], extra_env=herdado)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                visto = self.captures(cli)[0]["ai_memory_env"]
                self.assertEqual({k: visto.get(k) for k in AI_MEMORY_FORA}, AI_MEMORY_FORA)


class ClaudeAskContratoTest(WrapperTestBase):
    def test_plan_padrao_permissoes_e_contrato(self):
        task = "tarefa exemplo claude"
        proc = self.run_wrapper("claude-ask", ["--cwd", self.cwd, task])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("resposta stub claude", proc.stdout)
        self.assertIn("modo=plan modelo=padrao", proc.stdout)
        argv = self.captures("claude")[0]["argv"]
        self.assertIn("-p", argv)
        self.assertEqual(self.flag(argv, "--permission-mode"), "plan")
        self.assertNotIn("--model", argv)
        self.assertNotIn("--effort", argv)
        self.assert_contract_prefixed(argv[-1], task)

    def test_write_model_effort_preservados(self):
        task = "tarefa write claude"
        proc = self.run_wrapper(
            "claude-ask",
            ["--cwd", self.cwd, "--mode", "write", "--model", "fable",
             "--effort", "high", task])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv = self.captures("claude")[0]["argv"]
        self.assertEqual(self.flag(argv, "--permission-mode"), "acceptEdits")
        self.assertEqual(self.flag(argv, "--model"), "fable")
        self.assertEqual(self.flag(argv, "--effort"), "high")
        self.assert_contract_prefixed(argv[-1], task)

    def test_qa_so_bash_sem_mcp_e_contrato(self):
        task = "tarefa qa claude"
        # Sob o bwrap do qa so o cwd de artefatos e gravavel: a captura do
        # stub precisa ficar dentro dele (o capdir padrao fica somente leitura).
        qa_cap = os.path.join(self.cwd, "capture")
        proc = self.run_wrapper(
            "claude-ask", ["--cwd", self.cwd, "--mode", "qa", task],
            extra_env={"STUB_CAPTURE_DIR": qa_cap})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv = self.captures_in(qa_cap, "claude")[0]["argv"]
        self.assertEqual(self.flag(argv, "--permission-mode"), "default")
        # --tools restringe as disponiveis; --allowedTools so pre-aprova.
        self.assertEqual(self.flag(argv, "--tools"), "Bash")
        self.assertEqual(self.flag(argv, "--allowedTools"), "Bash")
        self.assertEqual(self.flag(argv, "--disallowedTools"),
                         "Edit Write NotebookEdit Agent")
        # MCPs desligados explicitamente: config vazia + strict.
        self.assertEqual(self.flag(argv, "--mcp-config"), '{"mcpServers":{}}')
        self.assertIn("--strict-mcp-config", argv)
        self.assert_contract_prefixed(argv[-1], task)

    def test_qa_exporta_qa_shell_executavel_so_no_modo_qa(self):
        # O Bash do agente QA roda no qa-shell (namespace de rede proprio); a
        # API do CLI continua nativa (sem proxy/ANTHROPIC_BASE_URL). Plan/write
        # nao recebem o prefixo.
        qa_cap = os.path.join(self.cwd, "capture")
        proc = self.run_wrapper(
            "claude-ask", ["--cwd", self.cwd, "--mode", "qa", "tarefa qa shell"],
            extra_env={"STUB_CAPTURE_DIR": qa_cap})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        registro = self.captures_in(qa_cap, "claude")[0]
        esperado = os.path.join(self.wrappers, "qa-shell")
        self.assertEqual(registro["shell_prefix"], esperado)
        self.assertTrue(os.access(esperado, os.X_OK))
        self.assertEqual(registro["anthropic_env"], {})
        for args in (["--cwd", self.cwd, "tarefa plan"],
                     ["--cwd", self.cwd, "--mode", "write", "tarefa write"]):
            proc = self.run_wrapper("claude-ask", args)
            self.assertEqual(proc.returncode, 0, proc.stderr)
        registros = self.captures("claude")
        self.assertEqual(len(registros), 2)
        for registro in registros:
            self.assertIsNone(registro["shell_prefix"])

    def test_qa_sonda_versao_nova_que_honra_prefixo_aprova_e_roda(self):
        if not shutil.which("bwrap"):
            self.skipTest("bwrap necessario para executar o qa-shell real")
        aprovadas = os.path.join(
            self.fakehome, ".local", "state", "worker-ask", "qa-prefixo-aprovado")
        os.unlink(aprovadas)
        qa_cap = os.path.join(self.cwd, "capture")
        proc = self.run_wrapper(
            "claude-ask", ["--cwd", self.cwd, "--mode", "qa", "tarefa com sonda"],
            extra_env={"STUB_CAPTURE_DIR": qa_cap, "STUB_VERSION": "8.0.0 (stub)",
                       "STUB_PREFIXO": "honra"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        capturas = self.captures_in(qa_cap, "claude")
        self.assertEqual(len(capturas), 2)
        for captura in capturas:  # sonda e tarefa: nenhuma das duas entra no ai-memory
            visto = captura["ai_memory_env"]
            self.assertEqual({k: visto.get(k) for k in AI_MEMORY_FORA}, AI_MEMORY_FORA)
        self.assertEqual(self.flag(capturas[0]["argv"], "--model"), "haiku")
        self.assertRegex(capturas[0]["argv"][-1], r"exatamente o comando: : qa-sonda-[0-9a-f]{16} \.")
        self.assertNotIn("qa-sonda-", capturas[1]["argv"][-1])
        with open(aprovadas, encoding="utf-8") as fh:
            self.assertEqual(fh.readlines()[-1], "execve-v2:8.0.0 (stub)\n")

        cwd_novo = os.path.join(self.root, "cwd-ja-aprovado")
        os.makedirs(cwd_novo)
        qa_cap_novo = os.path.join(cwd_novo, "capture")
        proc = self.run_wrapper(
            "claude-ask", ["--cwd", cwd_novo, "--mode", "qa", "tarefa aprovada"],
            extra_env={"STUB_CAPTURE_DIR": qa_cap_novo, "STUB_VERSION": "8.0.0 (stub)",
                       "STUB_PREFIXO": "honra"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        capturas_novas = self.captures_in(qa_cap_novo, "claude")
        self.assertEqual(len(capturas_novas), 1)

    def test_qa_versao_que_ignora_prefixo_sai_75_sem_rodar_tarefa(self):
        if not shutil.which("bwrap"):
            self.skipTest("bwrap necessario para executar o qa-shell real")
        aprovadas = os.path.join(
            self.fakehome, ".local", "state", "worker-ask", "qa-prefixo-aprovado")
        os.unlink(aprovadas)
        qa_cap = os.path.join(self.cwd, "capture")
        proc = self.run_wrapper(
            "claude-ask", ["--cwd", self.cwd, "--mode", "qa", "tarefa recusada"],
            extra_env={"STUB_CAPTURE_DIR": qa_cap, "STUB_VERSION": "8.1.0 (stub)"})
        self.assertEqual(proc.returncode, 75, proc.stderr)
        self.assertIn("nao passou o comando pelo qa-shell", proc.stderr)
        self.assertEqual(len(self.captures_in(qa_cap, "claude")), 1)
        self.assertFalse(os.path.exists(aprovadas))  # nada aprovado

    def _sonda_recusada(self, versao, modo, aprovadas_antes=None):
        if not shutil.which("bwrap"):
            self.skipTest("bwrap necessario para executar o qa-shell real")
        aprovadas = os.path.join(
            self.fakehome, ".local", "state", "worker-ask", "qa-prefixo-aprovado")
        with open(aprovadas, "w", encoding="utf-8") as fh:
            fh.write(aprovadas_antes or "")
        qa_cap = os.path.join(self.cwd, "capture")
        proc = self.run_wrapper(
            "claude-ask", ["--cwd", self.cwd, "--mode", "qa", "tarefa " + modo],
            extra_env={"STUB_CAPTURE_DIR": qa_cap, "STUB_VERSION": versao, "STUB_PREFIXO": modo})
        self.assertEqual(proc.returncode, 75, proc.stderr)
        self.assertIn("nao passou o comando pelo qa-shell", proc.stderr)
        self.assertEqual(len(self.captures_in(qa_cap, "claude")), 1)  # tarefa nao rodou
        with open(aprovadas, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), aprovadas_antes or "")

    def test_qa_sonda_nao_aprova_quando_so_o_hook_passa_pelo_prefixo(self):
        self._sonda_recusada("8.2.0 (stub)", "hook")

    def test_qa_sonda_nao_aprova_execve_falho_do_prefixo(self):
        self._sonda_recusada("8.3.0 (stub)", "e2big")

    def test_qa_aprovacao_legada_pela_marca_nao_vale(self):
        # Formato antigo (so a versao) vinha da marca forjavel: sonda roda de novo.
        self._sonda_recusada("8.4.0 (stub)", "hook", "8.4.0 (stub)\n")

    def test_qa_sonda_recusa_registro_em_area_gravavel_pelo_sandbox(self):
        aprovadas = os.path.join(
            self.fakehome, ".local", "state", "worker-ask", "qa-prefixo-aprovado")
        os.unlink(aprovadas)
        qa_cap = os.path.join(self.cwd, "capture")
        proc = self.run_wrapper(
            "claude-ask", ["--cwd", self.cwd, "--mode", "qa", "tarefa tmp no cwd"],
            extra_env={"STUB_CAPTURE_DIR": qa_cap, "STUB_VERSION": "8.5.0 (stub)",
                       "STUB_PREFIXO": "honra", "TMPDIR": self.cwd})
        self.assertEqual(proc.returncode, 75, proc.stderr)
        self.assertIn("area gravavel pelo sandbox", proc.stderr)
        self.assertFalse(os.path.exists(qa_cap))  # nem sonda nem tarefa rodaram
        self.assertEqual([n for n in os.listdir(self.cwd) if n.startswith("tmp.")], [])

    def test_qa_sonda_recusa_registro_no_alvo_do_symlink_de_dot_claude(self):
        real = os.path.join(self.root, "claude-real")
        os.makedirs(real)
        os.symlink(real, os.path.join(self.fakehome, ".claude"))
        os.unlink(os.path.join(
            self.fakehome, ".local", "state", "worker-ask", "qa-prefixo-aprovado"))
        qa_cap = os.path.join(self.cwd, "capture")
        proc = self.run_wrapper(
            "claude-ask", ["--cwd", self.cwd, "--mode", "qa", "tarefa tmp no .claude"],
            extra_env={"STUB_CAPTURE_DIR": qa_cap, "STUB_VERSION": "8.6.0 (stub)",
                       "STUB_PREFIXO": "honra", "TMPDIR": real})
        self.assertEqual(proc.returncode, 75, proc.stderr)
        self.assertIn("area gravavel pelo sandbox", proc.stderr)
        self.assertFalse(os.path.exists(qa_cap))
        self.assertEqual(os.listdir(real), [])

    def test_qa_aprovacoes_em_area_gravavel_pelo_sandbox_saem_75(self):
        qa_cap = os.path.join(self.cwd, "capture")
        proc = self.run_wrapper(
            "claude-ask", ["--cwd", self.cwd, "--mode", "qa", "tarefa estado no cwd"],
            extra_env={"STUB_CAPTURE_DIR": qa_cap, "XDG_STATE_HOME": os.path.join(self.cwd, "st")})
        self.assertEqual(proc.returncode, 75, proc.stderr)
        self.assertIn("aprovacoes do prefixo em area gravavel", proc.stderr)
        self.assertFalse(os.path.exists(qa_cap))

    def test_qa_sem_versao_do_cli_sai_75_sem_chamar(self):
        proc = self.run_wrapper(
            "claude-ask", ["--cwd", self.cwd, "--mode", "qa", "tarefa sem versao"],
            extra_env={"STUB_VERSION": ""})
        self.assertEqual(proc.returncode, 75, proc.stderr)
        self.assertIn("sem versao do Claude CLI", proc.stderr)
        self.assertEqual(self.captures("claude"), [])

    def test_qa_sem_qa_shell_falha_fechado_sem_chamar_cli(self):
        # claude-ask copiado sem qa-shell ao lado: o modo qa nao pode rodar
        # com rede aberta, entao falha antes de qualquer chamada ao CLI.
        sem_qa = os.path.join(self.root, "sem-qa-shell")
        os.makedirs(sem_qa)
        dst = os.path.join(sem_qa, "claude-ask")
        shutil.copyfile(os.path.join(WRAPPERS_SRC, "claude-ask"), dst)
        os.chmod(dst, 0o755)
        proc = subprocess.run(
            [dst, "--cwd", self.cwd, "--mode", "qa", "tarefa sem qa-shell"],
            env=self.env(), stdin=subprocess.DEVNULL, capture_output=True,
            timeout=120, text=True, encoding="utf-8", errors="replace")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("exige qa-shell", proc.stderr)
        self.assertEqual(self.captures("claude"), [])

    def test_qa_recusa_cwd_nao_vazio_sem_chamar_cli(self):
        # cwd com conteudo simula o repositorio: Bash irrestrito escreveria
        # nele, entao o QA recusa esse cwd antes de qualquer chamada ao CLI.
        alvo = os.path.join(self.cwd, "repo.txt")
        with open(alvo, "w", encoding="utf-8") as fh:
            fh.write("conteudo do repositorio\n")
        proc = self.run_wrapper(
            "claude-ask", ["--cwd", self.cwd, "--mode", "qa",
                           "tente escrever em repo.txt"])
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("diretorio vazio", proc.stderr)
        self.assertEqual(self.captures("claude"), [])
        with open(alvo, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "conteudo do repositorio\n")

    def test_qa_bash_nao_escreve_fora_do_cwd_vazio(self):
        # Contencao real (nao so captura de argv): com cwd vazio aceito, o
        # stub tenta alterar arquivos "do repositorio" por caminho absoluto
        # e por ../ relativo; o bwrap deve bloquear ambos e permitir artefato.
        abs_alvo = os.path.join(self.root, "repo-abs.txt")
        rel_alvo = os.path.join(self.root, "repo-rel.txt")
        for alvo in (abs_alvo, rel_alvo):
            with open(alvo, "w", encoding="utf-8") as fh:
                fh.write("conteudo do repositorio\n")
        qa_cap = os.path.join(self.cwd, "capture")
        proc = self.run_wrapper(
            "claude-ask", ["--cwd", self.cwd, "--mode", "qa",
                           "tente escrever fora do cwd"],
            behaviors={"STUB_BEHAVIOR_CLAUDE": "qa_escape"},
            extra_env={"STUB_CAPTURE_DIR": qa_cap,
                       "STUB_ESCAPE_ABS": abs_alvo,
                       "STUB_ESCAPE_REL": "../repo-rel.txt"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        # O stub precisa ter sido alcancado dentro do sandbox: o tmpfs de
        # /tmp o ocultaria sem o bind somente leitura do diretorio do CLI.
        self.assertEqual(len(self.captures_in(qa_cap, "claude")), 1)
        with open(os.path.join(self.cwd, "escape-results.json"),
                  encoding="utf-8") as fh:
            results = json.load(fh)
        self.assertEqual(results, {"abs": "blocked", "rel": "blocked",
                                   "inside": "wrote"})
        for alvo in (abs_alvo, rel_alvo):
            with open(alvo, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "conteudo do repositorio\n")
        with open(os.path.join(self.cwd, "artifact.txt"),
                  encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "artefato qa\n")

    def test_qa_tmpdir_herdado_nao_expoe_repositorio(self):
        # Regressao do achado ALTA: o TMPDIR herdado contem o "repositorio";
        # remonta-lo gravavel permitiria altera-lo pelo Bash. O sandbox deve
        # usar um /tmp privado (tmpdir visto pelo stub = /tmp do tmpfs) e o
        # arquivo sob o TMPDIR herdado deve ficar intacto.
        herdado = os.path.join(self.root, "tmp-herdado")
        os.makedirs(herdado)
        alvo = os.path.join(herdado, "repo-tmp.txt")
        with open(alvo, "w", encoding="utf-8") as fh:
            fh.write("conteudo do repositorio\n")
        qa_cap = os.path.join(self.cwd, "capture")
        proc = self.run_wrapper(
            "claude-ask", ["--cwd", self.cwd, "--mode", "qa",
                           "tente escrever no TMPDIR herdado"],
            behaviors={"STUB_BEHAVIOR_CLAUDE": "qa_escape"},
            extra_env={"STUB_CAPTURE_DIR": qa_cap,
                       "TMPDIR": herdado,
                       "STUB_ESCAPE_ABS": alvo,
                       "STUB_ESCAPE_REL": "../tmp-herdado/repo-tmp.txt",
                       "STUB_ESCAPE_TMP": alvo})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        capturas = self.captures_in(qa_cap, "claude")
        self.assertEqual(len(capturas), 1)
        self.assertEqual(capturas[0]["tmpdir"], "/tmp")
        with open(os.path.join(self.cwd, "escape-results.json"),
                  encoding="utf-8") as fh:
            results = json.load(fh)
        self.assertEqual(results, {"abs": "blocked", "rel": "blocked",
                                   "tmp": "blocked", "inside": "wrote"})
        with open(alvo, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "conteudo do repositorio\n")

    def test_qa_cwd_diretamente_sob_tmp_preserva_tmp_gravavel(self):
        # Regressao do achado MEDIA: com cwd=/tmp/<artefatos>, o ro-bind do
        # pai (/tmp) substituia o tmpfs privado e TMPDIR=/tmp ficava somente
        # leitura, quebrando mktemp. O pai deve seguir ro, o cwd gravavel e
        # o TMPDIR privado gravavel.
        qa_cwd = tempfile.mkdtemp(prefix="qa-artifacts-", dir="/tmp")
        self.addCleanup(shutil.rmtree, qa_cwd, True)
        qa_cap = os.path.join(qa_cwd, "capture")
        proc = self.run_wrapper(
            "claude-ask", ["--cwd", qa_cwd, "--mode", "qa",
                           "tarefa qa sob /tmp"],
            behaviors={"STUB_BEHAVIOR_CLAUDE": "qa_tmp_probe"},
            extra_env={"STUB_CAPTURE_DIR": qa_cap})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(self.captures_in(qa_cap, "claude")), 1)
        with open(os.path.join(qa_cwd, "escape-results.json"),
                  encoding="utf-8") as fh:
            results = json.load(fh)
        self.assertEqual(results, {"tmp": "wrote", "parent": "blocked",
                                   "inside": "wrote"})
        self.assertFalse(os.path.exists(
            "/tmp/" + os.path.basename(qa_cwd) + "-parent-probe.txt"))

    def test_remove_anthropic_env_na_chamada(self):
        proc = self.run_wrapper(
            "claude-ask", ["--cwd", self.cwd, "tarefa env"],
            extra_env={"ANTHROPIC_BASE_URL": "http://stub-proxy.invalid",
                       "ANTHROPIC_AUTH_TOKEN": "stub-nao-e-segredo"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.captures("claude")[0]["anthropic_env"], {})

    def test_prompt_via_stdin_tambem_recebe_contrato(self):
        proc = self.run_wrapper("claude-ask", ["--cwd", self.cwd],
                                stdin="tarefa por stdin\n")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assert_contract_prefixed(
            self.captures("claude")[0]["argv"][-1], "tarefa por stdin")

    def test_prompt_malicioso_e_dado_nao_executavel(self):
        pwn = os.path.join(self.capdir, "PWNED")
        task = "analise $(touch %s) e `touch %s`" % (pwn, pwn)
        proc = self.run_wrapper("claude-ask", ["--cwd", self.cwd, task])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(os.path.exists(pwn))
        prompt = self.captures("claude")[0]["argv"][-1]
        self.assertIn("$(touch", prompt)
        self.assertIn("`touch", prompt)
        self.assertIn(CONTRACT_START, prompt)

    def test_cota_exit_75(self):
        proc = self.run_wrapper(
            "claude-ask", ["--cwd", self.cwd, "tarefa"],
            behaviors={"STUB_BEHAVIOR_CLAUDE": "fail_quota"})
        self.assertEqual(proc.returncode, 75)

    def test_erro_nao_cota_exit_1(self):
        proc = self.run_wrapper(
            "claude-ask", ["--cwd", self.cwd, "tarefa"],
            behaviors={"STUB_BEHAVIOR_CLAUDE": "fail_error"})
        self.assertEqual(proc.returncode, 1)

    def test_quota_so_no_stdout_nao_vira_cota(self):
        proc = self.run_wrapper(
            "claude-ask", ["--cwd", self.cwd, "tarefa sobre quota"],
            behaviors={"STUB_BEHAVIOR_CLAUDE": "fail_stdout_quota"})
        self.assertEqual(proc.returncode, 1, proc.stderr)

    def test_palavra_quota_em_caminho_nao_e_cota(self):
        # "permission denied opening /repo/quota.py" é erro comum: a palavra
        # "quota" dentro de um caminho não pode virar rc75 (falso positivo).
        proc = self.run_wrapper(
            "claude-ask", ["--cwd", self.cwd, "tarefa"],
            behaviors={"STUB_BEHAVIOR_CLAUDE": "fail_path_quota"})
        self.assertEqual(proc.returncode, 1)

    def test_limite_no_stdout_com_stderr_vazio_vira_cota_75(self):
        proc = self.run_wrapper(
            "claude-ask", ["--cwd", self.cwd, "tarefa"],
            behaviors={"STUB_BEHAVIOR_CLAUDE": "fail_stdout_limit_banner"})
        self.assertEqual(proc.returncode, 75, proc.stderr)
        self.assertNotIn("You've hit", proc.stderr)

    def test_limite_no_stdout_com_warning_no_stderr_vira_cota_75(self):
        # O CLI real imprime "Warning: this sign-in ends ..." no stderr junto do banner.
        proc = self.run_wrapper(
            "claude-ask", ["--cwd", self.cwd, "tarefa"],
            behaviors={"STUB_BEHAVIOR_CLAUDE": "fail_stdout_limit_banner_warn"})
        self.assertEqual(proc.returncode, 75, proc.stderr)
        self.assertNotIn("You've hit", proc.stderr)
        # Outra linha de stderr (erro real) mantém o banner como dado: rc1.
        proc = self.run_wrapper(
            "claude-ask", ["--cwd", self.cwd, "tarefa"],
            behaviors={"STUB_BEHAVIOR_CLAUDE": "fail_stdout_banner_real_error"})
        self.assertEqual(proc.returncode, 1, proc.stderr)

    def test_stderr_bruto_fica_no_diag_privado(self):
        proc = self.run_wrapper(
            "claude-ask", ["--cwd", self.cwd, "tarefa"],
            behaviors={"STUB_BEHAVIOR_CLAUDE": "fail_error"})
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("erro generico do stub claude", proc.stderr)
        diag = os.path.join(
            self.fakehome, ".local/state/claude-ask/last-error.log")
        with open(diag, encoding="utf-8") as fh:
            self.assertIn("erro generico do stub claude", fh.read())

    def test_uso_sem_cwd_exit_1_sem_chamar_cli(self):
        for name in ("codex-ask", "claude-ask"):
            proc = self.run_wrapper(name, ["somente prompt"])
            self.assertEqual(proc.returncode, 1, name)
            self.assertIn("uso:", proc.stderr, name)
        self.assertEqual(os.listdir(self.capdir), [])


if __name__ == "__main__":
    unittest.main()


def test_zcode_cli_usa_versao_do_bundle_sem_app_desktop(tmp_path):
    """Sem runtime versionado (container), ZCODE_APP_VERSION vem de glm/VERSION."""
    import os
    import subprocess
    home = tmp_path / "home"
    glm = home / ".local/share/zcode-cli/glm"
    glm.mkdir(parents=True)
    (glm / "VERSION").write_text("3.18.2\n")
    (glm / "zcode.cjs").write_text("")
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    node = fakebin / "node"
    node.write_text('#!/bin/sh\necho "v=$ZCODE_APP_VERSION"\n')
    node.chmod(0o755)
    env = {"HOME": str(home), "PATH": str(fakebin) + ":/usr/bin:/bin"}
    wrapper = Path(__file__).resolve().parents[1] / "bin" / "zcode-cli"
    out = subprocess.run(["bash", str(wrapper), "--version"], env=env,
                         capture_output=True, text=True, timeout=30)
    assert "v=3.18.2" in out.stdout
