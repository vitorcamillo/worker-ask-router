#!/usr/bin/env python3
"""Mede cobertura e mutação apenas das funções indicadas de um arquivo Python.

Os artefatos gerados são exatamente os XML que ``scripts/quality_gate.py`` lê:
``<root>/target/site/jacoco/jacoco.xml`` e ``<root>/target/pit-reports/mutations.xml``.
Nada é escrito fora de ``<root>/target/`` e dos diretórios temporários.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

COVERAGE_TIMEOUT = 600.0

# Operador de origem -> token mutado.  Apenas os operadores pedidos na spec.
_OPERADORES = {
    "Eq": ("==", "!="),
    "NotEq": ("!=", "=="),
    "Is": ("is", "is not"),
    "IsNot": ("is not", "is"),
    "In": ("in", "not in"),
    "NotIn": ("not in", "in"),
    "Lt": ("<", ">="),
    "GtE": (">=", "<"),
    "Gt": (">", "<="),
    "LtE": ("<=", ">"),
}
_PALAVRAS = {"is", "is not", "in", "not in"}


def _erro(mensagem: str) -> int:
    print(f"check_delta: {mensagem}", file=sys.stderr)
    return 2


def _ambiente() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _dividir(valor: str) -> list[str]:
    return [item.strip() for item in valor.split(",") if item.strip()]


def _resolver(root: Path, rel: str) -> Path:
    caminho = Path(rel)
    if caminho.is_absolute():
        raise ValueError(f"caminho deve ser relativo ao --root: {rel}")
    alvo = (root / caminho).resolve()
    if not alvo.is_relative_to(root):
        raise ValueError(f"caminho fora do --root: {rel}")
    return alvo


def _faixas_funcoes(
    arvore: ast.AST, nomes: list[str]
) -> tuple[dict[str, tuple[int, int]], list[str]]:
    """Faixa (linha inicial do decorador/def, end_lineno) de cada função de topo."""

    faixas: dict[str, tuple[int, int]] = {}
    for no in getattr(arvore, "body", []):
        if not isinstance(no, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if no.name not in nomes:
            continue
        inicio = no.lineno
        if no.decorator_list:
            inicio = min(dec.lineno for dec in no.decorator_list)
        fim = no.end_lineno or no.lineno
        faixas[no.name] = (inicio, fim)
    faltantes = [nome for nome in nomes if nome not in faixas]
    return faixas, faltantes


def _carregar(root: Path, rel: str) -> tuple[Path, bytes, ast.AST]:
    caminho = _resolver(root, rel)
    if not caminho.is_file():
        raise ValueError(f"arquivo ausente: {rel}")
    dados = caminho.read_bytes()
    arvore = ast.parse(dados, filename=str(caminho))
    return caminho, dados, arvore


def _selecionar_fonte(dados: dict[str, Any], root: Path, fonte: Path) -> dict[str, Any] | None:
    arquivos = dados.get("files") or {}
    for chave, valor in arquivos.items():
        candidato = Path(chave)
        if not candidato.is_absolute():
            candidato = root / candidato
        try:
            if candidato.resolve() == fonte:
                return valor
        except OSError:
            continue
    # Cobertura pode gravar apenas o nome do arquivo; exige o mesmo basename.
    for chave, valor in arquivos.items():
        if Path(chave).name == fonte.name:
            return valor
    return None


def _escrever_jacoco(root: Path, linha: tuple[int, int], ramo: tuple[int, int]) -> None:
    relatorio = ET.Element("report", name="check-delta")
    ET.SubElement(relatorio, "counter", type="LINE", covered=str(linha[0]), missed=str(linha[1]))
    ET.SubElement(relatorio, "counter", type="BRANCH", covered=str(ramo[0]), missed=str(ramo[1]))
    destino = root / "target" / "site" / "jacoco" / "jacoco.xml"
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(ET.tostring(relatorio, encoding="unicode"), encoding="utf-8")


def _percentual(cobertos: int, perdidos: int, vazio: float) -> float:
    total = cobertos + perdidos
    return vazio if total <= 0 else round(100 * cobertos / total, 2)


# ---------------------------------------------------------------------------
# coverage
# ---------------------------------------------------------------------------


def _coverage(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    fonte, _dados, arvore = _carregar(root, args.source)
    nomes = _dividir(args.functions)
    if not nomes:
        return _erro("nenhuma função informada em --functions")
    faixas, faltantes = _faixas_funcoes(arvore, nomes)
    if faltantes:
        return _erro(f"função(ões) não encontrada(s): {', '.join(faltantes)}")
    testes = _dividir(args.tests)
    if not testes:
        return _erro("nenhum teste informado em --tests")
    for teste in testes:
        _resolver(root, teste)

    with tempfile.TemporaryDirectory(prefix="check-delta-cov-") as diretorio:
        tmp = Path(diretorio)
        data_file = tmp / ".coverage"
        json_file = tmp / "coverage.json"
        argv = [
            sys.executable,
            "-m",
            "coverage",
            "run",
            "--branch",
            f"--include={fonte}",
            f"--data-file={data_file}",
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            *testes,
        ]
        try:
            corrida = subprocess.run(
                argv,
                cwd=root,
                env=_ambiente(),
                capture_output=True,
                text=True,
                timeout=COVERAGE_TIMEOUT,
                check=False,
            )
        except FileNotFoundError as exc:
            return _erro(f"coverage/pytest não encontrado: {exc}")
        except subprocess.TimeoutExpired:
            return _erro("timeout ao executar o coverage")
        if corrida.returncode != 0:
            print(corrida.stdout[-2000:], file=sys.stderr)
            print(corrida.stderr[-2000:], file=sys.stderr)
            return _erro(f"pytest falhou no coverage (rc={corrida.returncode})")

        argv_json = [
            sys.executable,
            "-m",
            "coverage",
            "json",
            f"--data-file={data_file}",
            "-o",
            str(json_file),
        ]
        try:
            relatorio = subprocess.run(
                argv_json,
                cwd=root,
                env=_ambiente(),
                capture_output=True,
                text=True,
                timeout=COVERAGE_TIMEOUT,
                check=False,
            )
        except FileNotFoundError as exc:
            return _erro(f"coverage não encontrado: {exc}")
        except subprocess.TimeoutExpired:
            return _erro("timeout ao gerar o coverage.json")
        if relatorio.returncode != 0 or not json_file.is_file():
            print(relatorio.stderr[-2000:], file=sys.stderr)
            return _erro("coverage json falhou")

        dados = json.loads(json_file.read_text(encoding="utf-8"))
        entrada = _selecionar_fonte(dados, root, fonte)
        if entrada is None:
            return _erro("coverage não contém o arquivo medido")

    def dentro(linha: int) -> bool:
        return any(inicio <= linha <= fim for inicio, fim in faixas.values())

    linhas_cobertas = {ln for ln in (entrada.get("executed_lines") or []) if dentro(ln)}
    linhas_perdidas = {ln for ln in (entrada.get("missing_lines") or []) if dentro(ln)}
    ramos_cobertos = [
        par for par in (entrada.get("executed_branches") or [])
        if par and isinstance(par[0], int) and dentro(par[0])
    ]
    ramos_perdidos = [
        par for par in (entrada.get("missing_branches") or [])
        if par and isinstance(par[0], int) and dentro(par[0])
    ]

    linha = (len(linhas_cobertas), len(linhas_perdidas))
    ramo = (len(ramos_cobertos), len(ramos_perdidos))
    linha_pct = _percentual(*linha, vazio=100.0)
    ramo_pct = _percentual(*ramo, vazio=100.0)

    _escrever_jacoco(root, linha, ramo)
    for nome, (inicio, fim) in faixas.items():
        perdidas = sorted(ln for ln in linhas_perdidas if inicio <= ln <= fim)
        if perdidas:
            print(
                f"coverage: {nome}: linhas não cobertas {perdidas}",
                file=sys.stderr,
            )

    print(
        json.dumps(
            {
                "coverage_line_pct": linha_pct,
                "coverage_branch_pct": ramo_pct,
                "linhas_cobertas": linha[0],
                "linhas_perdidas": linha[1],
                "ramos_cobertos": ramo[0],
                "ramos_perdidos": ramo[1],
            }
        )
    )
    return 0 if linha_pct >= args.line_min and ramo_pct >= args.branch_min else 1


# ---------------------------------------------------------------------------
# mutation
# ---------------------------------------------------------------------------


def _offsets(dados: bytes) -> list[int]:
    """Início (em bytes) de cada linha, índice 0 = linha 1."""

    inicios = [0]
    for linha in dados.splitlines(keepends=True):
        inicios.append(inicios[-1] + len(linha))
    return inicios


def _abs(inicios: list[int], lineno: int, col: int) -> int:
    return inicios[lineno - 1] + col


def _trocar_token(segmento: str, antigo: str, novo: str) -> str | None:
    if antigo in _PALAVRAS:
        padrao = r"(?<![A-Za-z0-9_])" + re.escape(antigo) + r"(?![A-Za-z0-9_])"
        trocado, quantidade = re.subn(padrao, novo, segmento, count=1)
    else:
        posicao = segmento.find(antigo)
        if posicao < 0:
            return None
        trocado = segmento[:posicao] + novo + segmento[posicao + len(antigo):]
        quantidade = 1
    return trocado if quantidade == 1 else None


def _candidatos(
    dados: bytes, arvore: ast.AST, faixas: list[tuple[int, int]]
) -> list[dict[str, Any]]:
    inicios = _offsets(dados)

    def dentro(no: ast.AST) -> bool:
        ini = getattr(no, "lineno", None)
        fim = getattr(no, "end_lineno", None) or ini
        if ini is None:
            return False
        return any(a <= ini and fim <= b for a, b in faixas)

    def trecho(no: ast.AST) -> tuple[int, int]:
        return (
            _abs(inicios, no.lineno, no.col_offset),
            _abs(inicios, no.end_lineno, no.end_col_offset),
        )

    encontrados: list[dict[str, Any]] = []

    def adicionar(no: ast.AST, inicio: int, fim: int, novo: str, tipo: str) -> None:
        antigo = dados[inicio:fim].decode("utf-8")
        if antigo == novo:
            return
        encontrados.append(
            {
                "lineno": no.lineno,
                "col_offset": no.col_offset,
                "kind": tipo,
                "start": inicio,
                "end": fim,
                "old": antigo,
                "new": novo,
            }
        )

    for no in ast.walk(arvore):
        if not dentro(no):
            continue

        if isinstance(no, ast.Compare) and len(no.ops) == 1:
            par = _OPERADORES.get(type(no.ops[0]).__name__)
            if par:
                esquerda, direita = no.left, no.comparators[0]
                _, inicio = trecho(esquerda)
                fim, _ = trecho(direita)
                if 0 <= inicio <= fim <= len(dados):
                    segmento = dados[inicio:fim].decode("utf-8")
                    trocado = _trocar_token(segmento, par[0], par[1])
                    if trocado is not None:
                        adicionar(no, inicio, fim, trocado, f"Compare:{type(no.ops[0]).__name__}")
            continue

        if isinstance(no, ast.BoolOp) and len(no.values) >= 2:
            antigo = "and" if isinstance(no.op, ast.And) else "or"
            novo = "or" if antigo == "and" else "and"
            _, inicio = trecho(no.values[0])
            fim, _ = trecho(no.values[1])
            if 0 <= inicio <= fim <= len(dados):
                segmento = dados[inicio:fim].decode("utf-8")
                trocado = _trocar_token(segmento, antigo, novo)
                if trocado is not None:
                    adicionar(no, inicio, fim, trocado, f"BoolOp:{antigo}")
            continue

        if isinstance(no, ast.Constant):
            inicio, fim = trecho(no)
            if isinstance(no.value, bool):
                adicionar(no, inicio, fim, "False" if no.value else "True", "Constant:Bool")
            elif isinstance(no.value, int):
                adicionar(no, inicio, fim, str(no.value + 1), "Constant:Int")
            continue

        if isinstance(no, ast.UnaryOp) and isinstance(no.op, ast.Not):
            inicio = trecho(no)[0]
            fim = trecho(no.operand)[0]
            if 0 <= inicio <= fim <= len(dados):
                segmento = dados[inicio:fim].decode("utf-8")
                trocado, quantidade = re.subn(
                    r"(?<![A-Za-z0-9_])not(?![A-Za-z0-9_])", "", segmento, count=1
                )
                if quantidade == 1:
                    adicionar(no, inicio, fim, trocado, "UnaryOp:Not")
            continue

        if isinstance(no, ast.Return):
            if no.value is None:
                continue
            if isinstance(no.value, ast.Constant) and no.value.value is None:
                continue
            inicio, fim = trecho(no)
            adicionar(no, inicio, fim, "return None", "Return")

    encontrados.sort(key=lambda item: (item["lineno"], item["col_offset"], item["kind"]))
    validos: list[dict[str, Any]] = []
    for item in encontrados:
        mutado = (
            dados[: item["start"]]
            + item["new"].encode("utf-8")
            + dados[item["end"]:]
        )
        try:
            compile(mutado, "<mutante>", "exec")
        except (SyntaxError, ValueError):
            continue
        validos.append(item)
    return validos


def _amostrar(itens: list[dict[str, Any]], limite: int) -> list[dict[str, Any]]:
    if limite <= 0 or len(itens) <= limite:
        return itens
    passo = len(itens) / limite
    escolhidos: list[dict[str, Any]] = []
    vistos: set[int] = set()
    for indice in range(limite):
        alvo = int(indice * passo)
        if alvo not in vistos:
            vistos.add(alvo)
            escolhidos.append(itens[alvo])
    # Garante exatamente ``limite`` itens sem usar aleatoriedade.
    if len(escolhidos) < limite:
        for indice, item in enumerate(itens):
            if indice not in vistos:
                vistos.add(indice)
                escolhidos.append(item)
            if len(escolhidos) == limite:
                break
    return escolhidos


def _copiar_estagio(root: Path, source: str, testes: list[str], estagio: Path) -> None:
    resultado = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"],
        env=_ambiente(),
        capture_output=True,
        timeout=120,
        check=False,
    )
    if resultado.returncode != 0:
        saida = resultado.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"git ls-files falhou: {saida}")
    relativos = [item for item in resultado.stdout.decode("utf-8").split("\0") if item]
    vistos: set[str] = set()
    for rel in [*relativos, source, *testes]:
        if not rel or rel in vistos:
            continue
        vistos.add(rel)
        origem = _resolver(root, rel)
        if not origem.exists():
            continue
        if origem.is_dir():
            continue
        destino = estagio / rel
        destino.parent.mkdir(parents=True, exist_ok=True)
        if destino.exists() or destino.is_symlink():
            destino.unlink()
        shutil.copy2(origem, destino)


def _limpar_pycache(estagio: Path) -> None:
    for pasta in list(estagio.rglob("__pycache__")):
        shutil.rmtree(pasta, ignore_errors=True)


def _pytest(estagio: Path, testes: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    argv = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-x",
        "-p",
        "no:cacheprovider",
        *testes,
    ]
    return subprocess.run(
        argv,
        cwd=estagio,
        env=_ambiente(),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _escrever_mutacoes(root: Path, resultados: list[dict[str, Any]]) -> None:
    relatorio = ET.Element("mutations")
    for resultado in resultados:
        item = resultado["mutante"]
        ET.SubElement(
            relatorio,
            "mutation",
            name=item["kind"],
            line=str(item["lineno"]),
            detected="true" if resultado["morto"] else "false",
            status="KILLED" if resultado["morto"] else "SURVIVED",
        )
    destino = root / "target" / "pit-reports" / "mutations.xml"
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(ET.tostring(relatorio, encoding="unicode"), encoding="utf-8")


def _mutation(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    _, dados, arvore = _carregar(root, args.source)
    nomes = _dividir(args.functions)
    if not nomes:
        return _erro("nenhuma função informada em --functions")
    faixas, faltantes = _faixas_funcoes(arvore, nomes)
    if faltantes:
        return _erro(f"função(ões) não encontrada(s): {', '.join(faltantes)}")
    testes = _dividir(args.tests)
    if not testes:
        return _erro("nenhum teste informado em --tests")
    for teste in testes:
        _resolver(root, teste)

    mutantes = _amostrar(_candidatos(dados, arvore, list(faixas.values())), args.max)
    if not mutantes:
        return _erro("nenhum mutante gerado para as funções indicadas")

    resultados: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="check-delta-mut-") as diretorio:
        estagio = Path(diretorio)
        try:
            _copiar_estagio(root, args.source, testes, estagio)
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            return _erro(str(exc))
        estagio_fonte = estagio / args.source
        if not estagio_fonte.exists():
            return _erro(f"fonte não copiada para o estágio: {args.source}")

        try:
            baseline = _pytest(estagio, testes, args.timeout)
        except subprocess.TimeoutExpired:
            return _erro("timeout no baseline da mutação")
        if baseline.returncode != 0:
            print(baseline.stdout[-2000:], file=sys.stderr)
            print(baseline.stderr[-2000:], file=sys.stderr)
            return _erro(f"baseline vermelho (rc={baseline.returncode})")

        try:
            for item in mutantes:
                mutado = (
                    dados[: item["start"]]
                    + item["new"].encode("utf-8")
                    + dados[item["end"]:]
                )
                estagio_fonte.write_bytes(mutado)
                _limpar_pycache(estagio)
                try:
                    corrida = _pytest(estagio, testes, args.timeout)
                    morto = corrida.returncode != 0
                except subprocess.TimeoutExpired:
                    morto = True
                resultados.append({"mutante": item, "morto": morto})
                estagio_fonte.write_bytes(dados)
                _limpar_pycache(estagio)
        finally:
            estagio_fonte.write_bytes(dados)
            _limpar_pycache(estagio)

    mortos = sum(1 for resultado in resultados if resultado["morto"])
    total = len(resultados)
    sobreviventes = total - mortos
    score = round(100 * mortos / total, 2)

    _escrever_mutacoes(root, resultados)
    for resultado in resultados:
        if resultado["morto"]:
            continue
        item = resultado["mutante"]
        antigo = item["old"].strip().replace("\n", " ")
        novo = item["new"].strip().replace("\n", " ")
        print(
            f"{item['lineno']}:{item['col_offset']} {item['kind']} {antigo} → {novo}",
            file=sys.stderr,
        )

    print(
        json.dumps(
            {
                "mutation_score_pct": score,
                "mortos": mortos,
                "sobreviventes": sobreviventes,
                "total": total,
            }
        )
    )
    return 0 if score >= args.min_score else 1


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Cobertura e mutação apenas das funções indicadas de um arquivo"
    )
    sub = parser.add_subparsers(dest="acao", required=True)

    coverage = sub.add_parser("coverage", help="mede linhas e ramos das funções")
    coverage.add_argument("--root", required=True)
    coverage.add_argument("--source", required=True)
    coverage.add_argument("--functions", required=True)
    coverage.add_argument("--tests", required=True)
    coverage.add_argument("--line-min", type=float, default=90.0)
    coverage.add_argument("--branch-min", type=float, default=80.0)

    mutation = sub.add_parser("mutation", help="mutation testing das funções")
    mutation.add_argument("--root", required=True)
    mutation.add_argument("--source", required=True)
    mutation.add_argument("--functions", required=True)
    mutation.add_argument("--tests", required=True)
    mutation.add_argument("--max", type=int, default=60)
    mutation.add_argument("--min", dest="min_score", type=float, default=80.0)
    mutation.add_argument("--timeout", type=float, default=120.0)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.acao == "coverage":
            return _coverage(args)
        return _mutation(args)
    except (OSError, ValueError, SyntaxError, json.JSONDecodeError) as exc:
        return _erro(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
