# Spec: testes em processo do estado publicado pelo roteador

Criar UM arquivo novo: `tests/test_router_estado_unit.py`. Não alterar `worker_router.py` nem outro teste.
Sem commit. O objetivo é matar os mutantes das funções `_ativos_dir`, `_faxina_ativos`, `_publicar_estado` e
`_remover_estado` de `worker_router.py` (linhas ~423–533), que hoje só são exercitadas por subprocesso.

## Arranjo

Import igual ao de `tests/test_router_modelos.py`:

```python
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import worker_router as wr  # noqa: E402
```

Fixture `estado(tmp_path, monkeypatch)`: `monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))`,
`monkeypatch.setattr(wr, "_ESTADO", None)`, `monkeypatch.setattr(wr, "_ESTADO_FAXINA", False)` e
`monkeypatch.setattr(wr, "_RUN", {"run_id": "r1", "task_id": "t1", "orchestrator": "claude", "mode": "write", "cwd": "/p"})`.
Devolve `tmp_path / "worker-ask" / "ativos"` (conferir em `_state_dir()` o nome real da pasta e usar
`wr._ativos_dir()` se diferir). Pid morto para os testes: iniciar `subprocess.Popen([sys.executable, "-c", "pass"])`,
`wait()` e usar o `pid` dele.

## Casos (um `def test_...` por item, nomes descritivos)

1. `_ativos_dir()` termina em `ativos` e o pai é `wr._state_dir()`.
2. `_publicar_estado(fase="executando", executor="zcode", modelo="m", passo=1)` cria `<ativos>/<os.getpid()>.json`
   com `schema == 1`, `pid == os.getpid()`, `run_id == "r1"`, `task_id == "t1"`, `orchestrator == "claude"`,
   `mode == "write"`, `cwd == "/p"`, `fase == "executando"`, `executor == "zcode"`, `modelo == "m"`, `passo == 1`,
   `cadeia == []`, `inicio` e `atualizado` floats com `atualizado >= inicio`; o conteúdo termina em `\n` e não tem
   espaço depois de `,` ou `:` (separadores compactos).
3. Primeira publicação sem campos: `fase == "iniciando"`, `executor is None`, `modelo is None`, `passo == 0`.
4. Permissões: o arquivo tem modo `0o600` e a pasta `ativos` tem `0o700` (`stat.S_IMODE`), mesmo quando a pasta já
   existia com `0o755` antes da chamada.
5. Nenhum arquivo `.tmp-*` sobra em `ativos` depois de publicar.
6. Segunda publicação mantém `inicio` e `run_id`, troca `fase`/`passo` e não diminui `atualizado`.
7. `_RUN = None` → nada é criado (a pasta `ativos` não existe). `_RUN = {"event": "redo", ...}` → idem.
8. `ativos` sendo symlink para outra pasta → nada é escrito na pasta alvo. `ativos` sendo arquivo regular → não
   levanta e o arquivo continua igual.
9. Faxina na primeira publicação: com `<pid morto>.json`, `abc.json`, `<pid morto>.txt` e `<os.getpid()>.json`
   antigos na pasta, depois de publicar só `<pid morto>.json` sumiu.
10. Faxina roda uma vez por processo: depois da primeira publicação, criar outro `<pid morto>.json`; a segunda
    publicação não o apaga (`_ESTADO_FAXINA` já é `True`).
11. `_faxina_ativos(ativos)` direto: não apaga `.json` de pid vivo (`os.getpid()`); com `os.kill` trocado por função
    que levanta `PermissionError`, o arquivo fica; com função que levanta `OSError`, o arquivo fica; pasta
    inexistente não levanta.
12. Limite da faxina: com 205 arquivos `<n>.json` de pids mortos (usar `monkeypatch.setattr(wr.os, "kill", ...)`
    levantando `ProcessLookupError` e nomes `900001.json`…`900205.json`), sobram pelo menos 5 arquivos e no máximo
    5 + (arquivos que não são o 201º em diante) — afirmar `len(restantes) >= 5` e `len(restantes) < 205`.
13. `_remover_estado()` depois de publicar apaga `<os.getpid()>.json` e deixa `wr._ESTADO is None`.
14. `_remover_estado()` com `_ESTADO = {"pid": os.getpid() + 1}` e um arquivo `<os.getpid()>.json` presente: o
    arquivo fica e `_ESTADO` vira `None`. Com `_ESTADO = None` não levanta.
15. `_remover_estado()` com `ativos` symlink: o arquivo na pasta alvo fica.
16. Falha de escrita: com `monkeypatch.setattr(wr, "_write_all", <função que levanta OSError>)`, `_publicar_estado`
    não levanta, não cria `<pid>.json` e não deixa `.tmp-*`.

## Aceite

1. `env PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python3 -m pytest -q tests/test_router_estado_unit.py` passa (o
   orquestrador roda).
2. Cada caso acima tem teste que falha se a regra for desfeita no roteador.
3. Nenhum teste toca `~/.local/state` real: tudo sob `tmp_path`.

## Pronto

Responder no contrato de worker com `changed_files`. Se alguma regra acima contradisser o código real, devolver
`blocked_question` em vez de afrouxar o teste.
