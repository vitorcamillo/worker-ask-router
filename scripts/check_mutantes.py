"""Mutação dirigida: aplica trocas de texto declaradas, uma por vez, numa cópia temporária.

Serve ao delta que ``check_delta.py`` não muta (constante de texto, shell, heredoc). Cada
``--mutant ARQUIVO ANTIGO NOVO`` troca a única ocorrência de ANTIGO; o mutante morre quando o
comando de teste (depois de ``--``) falha ou estoura o tempo. Gera
``<root>/target/pit-reports/mutations.xml``, o formato que ``scripts/quality_gate.py`` lê.
Base vermelha, trecho ausente ou repetido e caminho fora da cópia são erro de infraestrutura
(rc 2), nunca morte. ANTIGO e NOVO não podem começar com hífen (o argparse leria uma opção).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_delta import (
    _ambiente,
    _copiar_estagio,
    _dividir,
    _escrever_mutacoes,
    _limpar_pycache,
)

_IGNORAR = shutil.ignore_patterns("__pycache__", "node_modules", ".git", "target")


def _erro(mensagem: str) -> int:
    print(f"check_mutantes: {mensagem}", file=sys.stderr)
    return 2


def _dentro(base: Path, rel: str) -> Path:
    caminho = (base / rel).resolve()
    caminho.relative_to(base.resolve())  # ValueError: saiu da pasta
    return caminho


def _copiar(root: Path, caminhos: list[str], estagio: Path) -> None:
    def ignorar(pasta, nomes):
        ignorados = _IGNORAR(pasta, nomes)
        for nome in set(nomes) - ignorados:
            entrada = Path(pasta) / nome
            if entrada.is_symlink():
                _dentro(root, str(entrada))
        return ignorados

    for rel in caminhos:
        origem, destino = _dentro(root, rel), _dentro(estagio, rel)
        if origem.is_dir():
            shutil.copytree(origem, destino, ignore=ignorar, dirs_exist_ok=True)
        elif origem.is_file():
            destino.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(origem, destino)
        else:
            raise ValueError(f"caminho inexistente em --copy: {rel}")


def _preparar(estagio: Path, arquivo: str, antigo: str, novo: str) -> dict[str, Any]:
    caminho = _dentro(estagio, arquivo)
    original = caminho.read_bytes()
    texto = original.decode("utf-8")
    vezes = texto.count(antigo) if antigo else 0
    if vezes != 1 or antigo == novo:
        raise ValueError(f"{arquivo}: trecho precisa ocorrer 1 vez e mudar (ocorre {vezes}): {antigo!r}")
    return {
        "kind": f"Texto:{arquivo}", "lineno": texto.count("\n", 0, texto.index(antigo)) + 1,
        "caminho": caminho.relative_to(estagio), "old": antigo, "new": novo,
        "mutado": texto.replace(antigo, novo).encode("utf-8"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", required=True)
    parser.add_argument("--copy", default="", help="caminhos a copiar; vazio = arquivos do git")
    parser.add_argument("--cwd", default=".", help="pasta do comando, relativa à cópia")
    parser.add_argument("--mutant", nargs=3, action="append", metavar=("ARQUIVO", "ANTIGO", "NOVO"))
    parser.add_argument("--min", dest="min_score", type=float, default=100.0)
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("comando", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    comando = args.comando[1:] if args.comando[:1] == ["--"] else args.comando
    if not comando or not args.mutant:
        return _erro("informe ao menos um --mutant e o comando de teste depois de --")
    root = Path(args.root).resolve()

    with tempfile.TemporaryDirectory(prefix="check-mutantes-") as pasta:
        estagio = Path(pasta)
        try:
            if _dividir(args.copy):
                _copiar(root, _dividir(args.copy), estagio)
            else:
                _copiar_estagio(root, "", [], estagio)
            mutantes = [_preparar(estagio, *item) for item in args.mutant]
            cwd = _dentro(estagio, args.cwd).relative_to(estagio)
            _limpar_pycache(estagio)
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            return _erro(str(exc))

        def rodar(item=None) -> subprocess.CompletedProcess[str] | None:
            with tempfile.TemporaryDirectory(prefix="check-corrida-") as pasta_copia:
                copia = Path(pasta_copia)
                shutil.copytree(estagio, copia, dirs_exist_ok=True)
                if item is not None:
                    (copia / item["caminho"]).write_bytes(item["mutado"])
                with subprocess.Popen(comando, cwd=copia / cwd, env=_ambiente(), start_new_session=True,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
                    try:
                        saida, erros = proc.communicate(timeout=args.timeout)
                    except subprocess.TimeoutExpired:
                        return None
                    finally:
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    return subprocess.CompletedProcess(comando, proc.returncode, saida, erros)

        try:
            base = rodar()
        except OSError as exc:
            return _erro(f"comando de teste não executa: {exc}")
        if base is None or base.returncode != 0:
            print((base.stdout + base.stderr)[-2000:] if base else "", file=sys.stderr)
            return _erro("base vermelha ou sem resposta: nada foi mutado")
        resultados: list[dict[str, Any]] = []
        for item in mutantes:
            try:
                corrida = rodar(item)
            except OSError as exc:
                return _erro(f"falha ao executar mutante: {exc}")
            resultados.append({"mutante": item, "morto": corrida is None or corrida.returncode != 0})

    _escrever_mutacoes(root, resultados)
    vivos = [r["mutante"] for r in resultados if not r["morto"]]
    for item in vivos:
        print(f"sobreviveu {item['kind']}:{item['lineno']} {item['old']!r} → {item['new']!r}",
              file=sys.stderr)
    total = len(resultados)
    score = round(100 * (total - len(vivos)) / total, 2)
    print(json.dumps({"mutation_score_pct": score, "mortos": total - len(vivos),
                      "sobreviventes": len(vivos), "total": total}))
    return 0 if score >= args.min_score else 1


if __name__ == "__main__":
    raise SystemExit(main())
