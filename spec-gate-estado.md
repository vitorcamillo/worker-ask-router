# Spec: plano do quality gate do estado publicado pelo roteador

Criar UM arquivo novo na raiz deste repositório (`worker-ask`): `quality-gate-estado-publicado.json`.
Não tocar em mais nada. Não rodar o gate (o orquestrador roda). Sem commit.

JSON válido, indentado com 1 espaço, com EXATAMENTE o conteúdo abaixo (copiar literalmente).

```json
{
 "schema_version": 1,
 "project_root": "/mnt/interno/BackupInterno/harness/worker-ask",
 "created_at": "2026-12-18T05:30:00+00:00",
 "scope": {
  "risk": "baixo: o roteador passa a gravar ativos/<pid>.json (sem prompt, spec, diff ou saida de executor) e apaga ao sair; toda falha de escrita e engolida e nao muda rc nem stdout",
  "changed_files": [
   "worker_router.py",
   "tests/test_router_estado_publicado.py",
   "tests/test_router_estado_unit.py"
  ],
  "acceptance": [
   "1 execucao real publica ativos/<pid>.json com fase, executor, modelo, passo e cadeia",
   "2 o arquivo some no fim, com sucesso ou falha, sem temporarios",
   "3 modos de consulta e mark-redo nao criam arquivo",
   "4 pasta ativos invalida (symlink ou arquivo) nao muda rc nem stdout",
   "5 faxina apaga json de pid morto, uma vez por processo, ate 200",
   "6 o estado nunca contem prompt, spec, diff nem saida do executor",
   "7 arquivo 0600 em pasta 0700, escrita atomica"
  ]
 },
 "checks": {
  "unit": {
   "applicable": true,
   "status": "NOT_RUN",
   "commands": [["env", "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1", "python3", "-m", "pytest", "-q", "tests/test_router_estado_unit.py", "tests/test_router_estado_publicado.py"]],
   "command_results": [],
   "evidence": ["tests/test_router_estado_unit.py"],
   "reason": "17 testes em processo das quatro funcoes novas e 8 por subprocesso"
  },
  "gherkin": {
   "applicable": true,
   "status": "NOT_RUN",
   "commands": [["env", "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1", "python3", "-m", "pytest", "-q", "tests/test_router_estado_publicado.py", "-k", "durante_execucao or sucesso_remove or falha_remove or modos_de_consulta"]],
   "command_results": [],
   "evidence": ["tests/test_router_estado_publicado.py"],
   "reason": "cenarios de negocio (publica durante a execucao, remove no fim, consulta nao publica) como testes nomeados; sem .feature neste repositorio"
  },
  "quality": {
   "applicable": true,
   "status": "NOT_RUN",
   "commands": [
    ["python3", "-m", "py_compile", "worker_router.py"],
    ["git", "diff", "--check", "--", "worker_router.py"],
    ["gitleaks", "detect", "--no-git", "--no-banner", "--redact", "--source", "tests/test_router_estado_unit.py"],
    ["gitleaks", "detect", "--no-git", "--no-banner", "--redact", "--source", "tests/test_router_estado_publicado.py"]
   ],
   "command_results": [],
   "evidence": ["worker_router.py"],
   "reason": "compilacao, whitespace e segredos no delta; ruff nao esta instalado nesta maquina"
  },
  "metrics": {
   "applicable": true,
   "status": "NOT_RUN",
   "commands": [["python3", "-c", "import ast,json\nfrom pathlib import Path\nr={n:sum(isinstance(x,ast.FunctionDef) and x.name.startswith('test_') for x in ast.walk(ast.parse(Path(n).read_text()))) for n in ('tests/test_router_estado_unit.py','tests/test_router_estado_publicado.py')}\nassert all(v>0 for v in r.values()),r\nprint(json.dumps(r))"]],
   "command_results": [],
   "evidence": ["tests/test_router_estado_unit.py"],
   "reason": "contagem real de testes novos por arquivo"
  },
  "mutation": {
   "applicable": true,
   "status": "NOT_RUN",
   "commands": [["python3", "scripts/check_delta.py", "mutation", "--root", ".", "--source", "worker_router.py", "--functions", "_ativos_dir,_faxina_ativos,_publicar_estado,_remover_estado", "--tests", "tests/test_router_estado_unit.py"]],
   "command_results": [],
   "evidence": ["scripts/check_delta.py", "worker_router.py"],
   "reason": "mutantes nas quatro funcoes novas em copia temporaria; os 5 sobreviventes sao equivalentes (modo do mkdir corrigido pelo chmod seguinte, parents/exist_ok com a pasta pai ja criada, sentinela do fd)",
   "thresholds": {"mutation_score_pct": 80}
  },
  "coverage": {
   "applicable": true,
   "status": "NOT_RUN",
   "commands": [["python3", "scripts/check_delta.py", "coverage", "--root", ".", "--source", "worker_router.py", "--functions", "_ativos_dir,_faxina_ativos,_publicar_estado,_remover_estado", "--tests", "tests/test_router_estado_unit.py"]],
   "command_results": [],
   "evidence": ["scripts/check_delta.py", "worker_router.py"],
   "reason": "linhas e ramos das quatro funcoes novas (escopo do delta, nao do arquivo inteiro)",
   "thresholds": {"coverage_line_pct": 90, "coverage_branch_pct": 80}
  },
  "acceptance": {
   "applicable": true,
   "status": "NOT_RUN",
   "commands": [["env", "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1", "python3", "-m", "pytest", "-q", "tests/test_router_estado_publicado.py", "tests/test_router_estado_unit.py"]],
   "command_results": [],
   "evidence": ["tests/test_router_estado_publicado.py"],
   "reason": "criterios 1 a 7 nos dois arquivos de teste"
  },
  "qa": {
   "applicable": true,
   "status": "NOT_RUN",
   "commands": [["env", "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1", "python3", "-m", "pytest", "-q", "tests/test_router_estado_unit.py", "tests/test_router_estado_publicado.py", "-k", "symlink or falha or limite or redo or outro_pid or arquivo_regular or nao_contem_prompt"]],
   "command_results": [],
   "evidence": ["tests/test_router_estado_unit.py"],
   "reason": "negativos e limites: symlink, arquivo regular no lugar da pasta, falha de escrita, limite de 200, redo, pid alheio, prompt fora do estado. Regressao do roteador inteiro: 1443 passando apos a mudanca em worker_router.py"
  },
  "e2e": {
   "applicable": true,
   "status": "NOT_RUN",
   "commands": [["env", "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1", "python3", "-m", "pytest", "-q", "tests/test_router_estado_publicado.py", "-k", "durante_execucao or segunda_tentativa"]],
   "command_results": [],
   "evidence": ["tests/test_router_estado_publicado.py"],
   "reason": "CLI real do roteador por subprocesso com wrappers falsos no PATH: o arquivo e lido de dentro do executor na primeira e na segunda tentativa"
  }
 },
 "metrics": {
  "unit_pass_rate": null,
  "gherkin_pass_rate": null,
  "acceptance_pass_rate": null,
  "qa_pass_rate": null,
  "e2e_pass_rate": null,
  "coverage_line_pct": null,
  "coverage_branch_pct": null,
  "mutation_score_pct": null
 }
}
```

## Aceite

1. O arquivo existe, é JSON válido e é igual ao bloco acima.
2. Nenhum outro arquivo é criado ou alterado.

## Pronto

Responder no contrato de worker com `changed_files`.
