#!/usr/bin/env python3
"""Planeja, executa e valida o quality gate universal dos agentes.

O plano usa argv (nunca shell=True) para que o agente possa registrar comandos
reproduzíveis sem transformar saída do modelo em código executável.

Credenciais viram `[REDACTED]` no relatório. Limites conhecidos e aceitos:
- senha com menos de 8 caracteres colada a outra palavra da saída continua visível, salvo em `-pX`: ocultar a senha
  `test` apagaria parte de `test_login.py`. Num argumento de comando, com 4 ou mais, o argumento inteiro é ocultado;
- palavra de resultado (`PASS`, `ok`, `true`) ou número com menos de 6 dígitos, visto só na saída e fora de URL, de
  opção `--` ou de senha citada com várias palavras, não é ocultado nos outros comandos (`test_token: ok`);
- palavra com menos de 4 caracteres de uma senha com espaços só é ocultada nos outros comandos se veio da saída;
- senha sem espaços some inteira, não por pedaços: o `EXEMPLO9` de `alpha/EXEMPLO9` sozinho continua visível, porque
  ocultar pedaços apagaria os nomes de pasta de `SENHA=/run/secrets/db`. Em cookie, os trechos entre `&` e `,` somem;
- sinal solto de uma senha citada ou de um cookie (`-`, `/`) não é ocultado para preservar separadores;
- valores curtos de cookies, como `1` ou `X`, também ocultam números ou palavras iguais isolados em outras saídas;
- linha de comando impressa na saída (`mysql -pX`, `curl -u ana:X`) não é interpretada como a do próprio plano;
- senha de várias palavras sem aspas, ou com aspas que não fecham, só tem a primeira palavra reconhecida com certeza
  (`password: MEIO FIM`).
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import urllib.parse
import xml.etree.ElementTree as ET
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

CATEGORIAS = (
    "unit",
    "gherkin",
    "quality",
    "metrics",
    "mutation",
    "coverage",
    "acceptance",
    "qa",
    "e2e",
)
STATUS = {"NOT_RUN", "PASS", "FAIL", "BLOCKED", "N/A"}
METRICAS = (
    "unit_pass_rate",
    "gherkin_pass_rate",
    "acceptance_pass_rate",
    "qa_pass_rate",
    "e2e_pass_rate",
    "coverage_line_pct",
    "coverage_branch_pct",
    "mutation_score_pct",
)
METRICAS_CRITICAS = (
    "coverage_line_pct",
    "coverage_branch_pct",
    "mutation_score_pct",
)
_TAXAS = {
    "unit": "unit_pass_rate",
    "gherkin": "gherkin_pass_rate",
    "acceptance": "acceptance_pass_rate",
    "qa": "qa_pass_rate",
    "e2e": "e2e_pass_rate",
}
_SEGREDO = re.compile(
    r"""(?i)(token|password|passwd|secret|api[_-]?key|cookie)["']?\s*[:=]\s*["']?([^\s,;"']+)"""
)


def _numero_mensuravel(valor: Any) -> bool:
    return isinstance(valor, (int, float)) and not isinstance(valor, bool) and math.isfinite(valor)


def _avaliar_thresholds(
    check: dict[str, Any], metricas: dict[str, Any]
) -> list[tuple[str, str]]:
    """Devolve (tipo, motivo) para thresholds inválidos ou não atendidos."""

    if "thresholds" not in check:
        return []
    thresholds = check.get("thresholds")
    if not isinstance(thresholds, dict) or not thresholds:
        return [("invalid", "thresholds deve ser um objeto não vazio")]

    problemas: list[tuple[str, str]] = []
    for nome, minimo in thresholds.items():
        if nome not in METRICAS:
            problemas.append(("invalid", f"threshold desconhecido ({nome})"))
            continue
        if not _numero_mensuravel(minimo) or minimo < 0:
            problemas.append(("invalid", f"threshold inválido para {nome}"))
            continue
        valor = metricas.get(nome)
        if not _numero_mensuravel(valor):
            problemas.append(("missing", f"threshold exige métrica numérica ({nome})"))
        elif valor < minimo:
            problemas.append(("below", f"{nome} abaixo do threshold ({valor} < {minimo})"))
    return problemas


def _problemas_threshold_categoria(
    categoria: str, check: dict[str, Any], metricas: dict[str, Any]
) -> list[tuple[str, str]]:
    if categoria in {"coverage", "mutation"} and "thresholds" not in check:
        return [("invalid", "thresholds explícitos são obrigatórios")]
    return _avaliar_thresholds(check, metricas)


def _percentual(cobertos: int, perdidos: int) -> float | None:
    total = cobertos + perdidos
    return None if total <= 0 else round(100 * cobertos / total, 2)


_RELATORIOS = {
    "coverage": ("target/site/jacoco/jacoco.xml", "coverage/lcov.info", "lcov.info", "coverage.lcov"),
    "mutation": ("target/pit-reports/mutations.xml", "reports/mutation/mutation.json"),
}
_METRICAS_BLOCO = {
    "coverage": ("coverage_line_pct", "coverage_branch_pct"),
    "mutation": ("mutation_score_pct",),
}


class _LinkRelatorio(ValueError):
    pass


def _fotografar_relatorios(
    raiz: Path, categoria: str, formatos: dict[Path, str] | None = None
) -> dict[Path, bytes]:
    foto = {}
    diretorios = [raiz]
    for nivel in range(3):
        proximos = []
        for pasta in diretorios:
            for relativo in _RELATORIOS.get(categoria, ()):
                try:
                    # Mover o destino de um link descartaria outro arquivo do projeto.
                    if (pasta / relativo).is_symlink():
                        raise _LinkRelatorio(f"relatório é um link simbólico: {relativo}")
                    real = (pasta / relativo).resolve(strict=True)
                    if real.is_relative_to(raiz) and real.is_file():
                        # O destino de um link interno pode ter outra extensão.
                        if formatos is not None:
                            formatos[real] = Path(relativo).suffix
                        resumo = hashlib.sha256()
                        with real.open("rb") as arquivo:
                            while trecho := arquivo.read(1024 * 1024):
                                resumo.update(trecho)
                        foto[real] = resumo.digest()
                except (OSError, RuntimeError):
                    continue
            if nivel < 2:
                try:
                    for filho in pasta.iterdir():
                        if filho.name.startswith(".") or filho.name == "node_modules":
                            continue
                        try:
                            if filho.resolve(strict=True).is_relative_to(raiz) and filho.is_dir():
                                proximos.append(filho)
                        except (OSError, RuntimeError):
                            continue
                except OSError:
                    continue
        diretorios = proximos
    return foto


def _fonte(raiz, relatorio, valor):
    if Path(valor).is_absolute():
        return str(Path(valor).resolve())
    for pasta in relatorio.parents:
        if (pasta / valor).exists():
            return str((pasta / valor).resolve())
        if pasta == raiz:
            break
    return f"{relatorio.parent}:{valor}"


def _ler_lcov(raiz, caminho, linhas, ramos):
    fonte = None
    linhas_locais, ramos_locais, declarados = {}, {}, {}

    def finalizar():
        for tabela, destino, total, cobertos in (
            (linhas_locais, linhas, "LF", "LH"), (ramos_locais, ramos, "BRF", "BRH")
        ):
            if ((total in declarados and declarados[total] != len(tabela))
                    or (cobertos in declarados and declarados[cobertos] != sum(tabela.values()))):
                raise ValueError("Totais LCOV inconsistentes")
            for chave, hit in tabela.items():
                destino[chave] = hit or destino.get(chave, False)
            tabela.clear()
        declarados.clear()

    for registro in caminho.read_text(encoding="utf-8-sig").splitlines():
        tipo, _, valor = registro.partition(":")
        if tipo == "SF" and valor:
            if fonte:
                finalizar()
            fonte = _fonte(raiz, caminho, valor)
        elif tipo in ("LF", "LH", "BRF", "BRH"):
            if not fonte or tipo in declarados:
                raise ValueError("Total LCOV fora de registro ou duplicado")
            declarados[tipo] = int(valor)
        elif tipo in ("DA", "BRDA") and fonte:
            if tipo == "DA":
                numero, hits, *_ = valor.split(",")
                tabela, chave = linhas_locais, (fonte, int(numero))
            else:
                numero, bloco, resto = valor.split(",", 2)
                ramo, hits = resto.rsplit(",", 1)
                tabela, chave = ramos_locais, (fonte, int(numero), bloco, ramo)
                if hits == "-":
                    hits = "0"
            tabela[chave] = (int(hits) > 0) or tabela.get(chave, False)
        elif tipo == "end_of_record":
            finalizar()
            fonte = None
    if fonte:
        finalizar()


def _finalizar_relatorio(raiz, caminho, reserva, antes):
    # Um touch pode criar um arquivo vazio. Nesse caso, preserve o original.
    if caminho.resolve() != caminho or not caminho.is_relative_to(raiz):
        raise OSError(f"destino do relatório mudou; original preservado em {reserva}")
    if caminho.is_file() and caminho.stat().st_size:
        antes.pop(caminho)
        reserva.unlink()
    else:
        caminho.parent.mkdir(parents=True, exist_ok=True)
        reserva.replace(caminho)


def _executar_bloco(comandos, raiz, categoria, timeout, gerais, segredos_saida):
    antes = _fotografar_relatorios(raiz, categoria) if categoria in _RELATORIOS else {}
    with ExitStack() as pilha:
        if antes:
            pasta = Path(tempfile.mkdtemp(dir=raiz, prefix=".quality-gate-"))
            pilha.callback(pasta.rmdir)
            for indice, caminho in enumerate(antes):
                reserva = pasta / str(indice)
                try:
                    caminho.rename(reserva)
                except OSError:
                    # Sem permissão de mover, ainda exija mudança de conteúdo.
                    continue
                pilha.callback(_finalizar_relatorio, raiz, caminho, reserva, antes)
        resultados = [_executar_comando(cmd, raiz, timeout, gerais, segredos_saida) for cmd in comandos]
    return resultados, antes


def _medir(raiz, categoria, antes) -> dict[str, float]:
    linhas, ramos = {}, {}
    totais = {"LINE": [0, 0], "BRANCH": [0, 0], "MUT": [0, 0]}
    try:
        formatos = {}
        for caminho, foto in _fotografar_relatorios(raiz, categoria, formatos).items():
            if antes.get(caminho) == foto:
                continue
            if formatos[caminho] == ".xml":
                raiz_xml = ET.parse(caminho).getroot()
                if categoria == "coverage":
                    for contador in raiz_xml.findall("counter"):
                        tipo = contador.get("type")
                        if tipo in ("LINE", "BRANCH"):
                            totais[tipo][0] += int(contador.attrib["covered"])
                            totais[tipo][1] += int(contador.attrib["missed"])
                else:
                    for item in raiz_xml.findall("mutation"):
                        detectada = item.get("detected", "").lower() == "true" or item.get("status") == "KILLED"
                        totais["MUT"][int(not detectada)] += 1
            elif categoria == "coverage":
                _ler_lcov(raiz, caminho, linhas, ramos)
            else:
                dados = json.loads(caminho.read_text(encoding="utf-8"))
                for arquivo in dados["files"].values():
                    for item in arquivo["mutants"]:
                        status = item["status"]
                        if status in ("Killed", "Timeout"):
                            totais["MUT"][0] += 1
                        elif status in ("Survived", "NoCoverage"):
                            totais["MUT"][1] += 1
    except (ET.ParseError, OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
        return {}
    for tipo, tabela in (("LINE", linhas), ("BRANCH", ramos)):
        cobertos = sum(tabela.values())
        totais[tipo][0] += cobertos
        totais[tipo][1] += len(tabela) - cobertos
    tipos = ("LINE", "BRANCH") if categoria == "coverage" else ("MUT",)
    return {
        nome: valor for nome, tipo in zip(_METRICAS_BLOCO[categoria], tipos)
        if (valor := _percentual(*totais[tipo])) is not None
    }


def _agora() -> str:
    return datetime.now(timezone.utc).isoformat()


_OPCAO_NUMERADA = re.compile(r"(?i)(?<![\w.+/-])[\w.+/-]*password[123](?=[:=]|$)")


_ESPACO_NUMERADA = re.compile(r"(?i)(password[123])[ \t]*([:=])[ \t]*")
# O valor pode ter aspas em qualquer ponto; sem a aspa final, vai até o fim da linha.
_VALOR_NUMERADO = re.compile(
    r"""(?i)password[123][:=]((?:"(?:\\.|[^"\\])*"|'[^']*'|\\.|[^\s"'\\])*(?:["'][^\n]*)?)""", re.S
)
_TRECHO_CITADO = re.compile(r""""(?:\\.|[^"\\])*"|'[^']*'""", re.S)
# Na URL, inclusive & e ; podem fazer parte da senha.
_PALAVRA_URL = re.compile(rf"""(?:{_TRECHO_CITADO.pattern}|\\.|[^\s"'\\])+""", re.S)


# E-mail completo entre aspas e isolado: não é o resto da senha de uma URL.
_CONTATO_CITADO = re.compile(r"""(?<=\s)(["'])[\w.+-]+@[\w-]+(?:\.[\w-]+)+\1(?=[.,;:!?]*(?:\s|$))""")


def _url_ambigua(linha):
    """Em `://a:1&--password1=b@c` não se sabe onde a senha começa nem termina."""
    linha = _ESPACO_NUMERADA.sub(r"\1\2", linha)
    sem_contatos = _CONTATO_CITADO.sub(lambda m: " " * len(m[0]), linha)
    def ultima_aspa(texto):
        return max(map(texto.rfind, ("'", '"', "\\ ")))

    completa, filtrada = ultima_aspa(linha), ultima_aspa(sem_contatos)
    for m in re.finditer(r"\S+", linha):
        url = m[0].partition("://")[2]
        inicio = m.end() - len(url)
        fim = next((n.end() for n in _OPCAO_NUMERADA.finditer(url) if "--" in n[0] and n.end() < len(url)), None)
        if fim is None:
            continue
        # Aspas fechadas antes da URL não ligam o contato à senha.
        prefixo = _TRECHO_CITADO.sub("", linha[:inicio])
        aspa = completa if re.search(r"""['"\\]""", prefixo) else filtrada
        if "@" in url or aspa > inicio + fim:
            return True
    return False


def _tem_url_ambigua(texto):
    if "://" not in texto:
        return False
    # Uma quebra de linha entre aspas faz parte do valor.
    texto = _TRECHO_CITADO.sub(lambda m: " ".join(m[0].splitlines()), texto)
    return any(map(_url_ambigua, texto.splitlines()))


def _registrar_url_ambigua(texto, trocas):
    # Cada leitura possível é registrada: a senha pode reaparecer sozinha em outro comando.
    texto = _ESPACO_NUMERADA.sub(r"\1\2", texto)
    for url in dict.fromkeys(re.findall(r"""://([^\s'"]+)""", texto) + re.findall(r"://(\S+)", texto)):
        opcoes = [n for n in _OPCAO_NUMERADA.finditer(url) if "--" in n[0]]
        if not opcoes:
            continue
        for separadores in ("?#&;,", "&;,"):
            for nome, valor in re.findall(rf"[{separadores}]([\w.+/-]+)[:=]([^{separadores}]+)", url):
                if _chave_sensivel(nome, valor):
                    _registrar(valor, trocas)
        usuario = re.match(r"[^:/@]*:", url[:url.index("--", opcoes[0].start())])
        inicio = usuario.end() if usuario else 0
        fins = [n.end() + 1 for n in opcoes]
        for a, b in zip([inicio] + fins, [url.index("--", n.start()) for n in opcoes] + [len(url)]):
            trecho = url[a:b].rstrip(";,&")
            if a > inicio:
                _registrar(re.split(r"[&;,][\w.+/-]+[:=]", trecho, maxsplit=1)[0], trocas)
            if a or usuario or "@" in trecho:
                for valor in filter(None, (trecho, trecho.partition("@")[0], trecho.rpartition("@")[0])):
                    _registrar(valor, trocas)
    valores = [m[1] for m in _VALOR_NUMERADO.finditer(texto)]
    # As aspas de um valor podem engolir a opção seguinte: cada opção também é lida sozinha.
    valores += [_VALOR_NUMERADO.match("password1=" + parte)[1] for parte in re.split("(?i)password[123][:=]", texto)[1:]]
    for m in _PALAVRA_URL.finditer(texto):
        # O shell concatena trechos citados, escapes e texto antes de separar as palavras.
        if "://" not in m[0]:
            continue
        url = shlex.split(m[0])[0].partition("://")[2]
        fim = next((n.end() for n in _OPCAO_NUMERADA.finditer(url) if "--" in n[0]), len(url))
        valores.append(url[fim + 1:])
    for bruto in valores:
        # O shell junta trechos com aspas: PALA"VRA TE"STE vale PALAVRA TESTE.
        inteiro = re.sub(r"""["'\\]""", "", bruto)
        for palavra in (*bruto.split(), inteiro, *inteiro.split(), *re.split(r"""[\s"'\\]+""", bruto)):
            for valor in (palavra, palavra.partition("@")[0], palavra.rpartition("@")[0]):
                if len(valor) >= 4:
                    _registrar(valor, trocas)


# Em opções numeradas, //, &, ; e vírgula podem fazer parte da senha; o campo vizinho é preservado.
_SENHA_NUMERADA = re.compile(
    r"""(?i)(?<![\w.+/-])(--[\w.+/-]*password[123]\s*[:=]\s*)"""
    r"""[^\s"']+?(?=$|[\s"']|[&,;]--[\w.+/-]{0,128}password[123]\s*[:=]|[&,;][\w.+/-]+\s*[:=]\s*(?:["']|\[REDACTED\](?=$|[\s"'&,;])))"""
)


_LIMITE_SAIDA = 2000


def _redigir(texto: str, limite: int | None = _LIMITE_SAIDA) -> str:
    # A senha pode começar antes da URL e seguir depois dela: nenhum trecho dessa saída é seguro.
    if _tem_url_ambigua(texto):
        return _MASCARA
    texto = _SENHA_NUMERADA.sub(r"\1[REDACTED]", texto)
    texto = re.sub(r"""(://[^:/@\s'"]*:)[^/\s'"]+@""", r"\1[REDACTED]@", texto)
    texto = _mascarar_texto(texto, {}, saida=True)
    texto = _SEGREDO.sub(r"\1=[REDACTED]", texto)
    texto = re.sub(r"\b(?:sk|ghp|github_pat)_[A-Za-z0-9_\-]{12,}\b", "[REDACTED]", texto)
    texto = re.sub(r"(?i)\bbearer\s+[A-Za-z0-9._\-]+", "Bearer [REDACTED]", texto)
    texto = re.sub(
        r"\b(?:xox[bpars]|xapp|AKIA|ASIA)[A-Za-z0-9\-_]{10,}\b", "[REDACTED]", texto
    )
    texto = _SENHA_NUMERADA.sub(r"\1[REDACTED]", texto)
    return texto if limite is None else texto[-limite:]


def _evidencia_existe(relatorio: dict[str, Any], check: dict[str, Any], item: Any) -> bool:
    if not isinstance(item, str) or not item.strip():
        return False
    if item in {"command_results", "stdout", "stderr"}:
        resultados = check.get("command_results")
        return isinstance(resultados, list) and len(resultados) > 0
    caminho = item.split("#", 1)[0]
    if caminho.startswith(("http://", "https://")):
        return True
    raiz = Path(str(relatorio.get("project_root") or ".")).resolve()
    alvo = Path(caminho)
    if not alvo.is_absolute():
        alvo = raiz / alvo
    return alvo.exists()


def _check() -> dict[str, Any]:
    return {
        "applicable": True,
        "status": "NOT_RUN",
        "commands": [],
        "command_results": [],
        "evidence": [],
        "reason": "",
    }


def novo_plano(root: str | Path) -> dict[str, Any]:
    """Cria um plano que não permite esquecer nenhuma categoria."""

    return {
        "schema_version": 1,
        "project_root": str(Path(root).resolve()),
        "created_at": _agora(),
        "scope": {"changed_files": [], "risk": "não classificado"},
        "checks": {categoria: _check() for categoria in CATEGORIAS},
        "metrics": {nome: None for nome in METRICAS},
    }


def validar_relatorio(relatorio: dict[str, Any]) -> list[str]:
    """Retorna todos os motivos que impedem a liberação."""

    erros: list[str] = []
    if not isinstance(relatorio, dict) or relatorio.get("schema_version") != 1:
        return ["schema_version deve ser 1"]

    checks = relatorio.get("checks")
    if not isinstance(checks, dict):
        return ["checks deve ser um objeto"]

    faltantes = [categoria for categoria in CATEGORIAS if categoria not in checks]
    if faltantes:
        erros.append(f"categorias ausentes: {', '.join(faltantes)}")

    for categoria in CATEGORIAS:
        check = checks.get(categoria)
        if not isinstance(check, dict):
            erros.append(f"{categoria}: check inválido")
            continue

        status = check.get("status")
        aplicavel = check.get("applicable", True)
        evidencia = check.get("evidence") or []
        motivo = str(check.get("reason") or "").strip()
        if status not in STATUS:
            erros.append(f"{categoria}: status inválido ({status!r})")
            continue
        if status == "NOT_RUN":
            erros.append(f"{categoria}: NOT_RUN não libera a entrega")
        if status == "N/A":
            if aplicavel is not False:
                erros.append(f"{categoria}: N/A exige applicable=false")
            if not motivo:
                erros.append(f"{categoria}: N/A exige reason")
            if not evidencia:
                erros.append(f"{categoria}: N/A exige evidence")
        elif aplicavel is False:
            erros.append(f"{categoria}: applicable=false exige status N/A")
        if status == "PASS":
            resultados = check.get("command_results")
            if not isinstance(resultados, list) or not resultados:
                erros.append(f"{categoria}: PASS exige command_results não vazio")
            elif any(
                not isinstance(item, dict) or type(item.get("returncode")) is not int or item["returncode"] != 0
                for item in resultados
            ):
                erros.append(f"{categoria}: PASS exige todos os command_results com returncode 0")
            comandos = check.get("commands")
            if not isinstance(comandos, list) or not all(map(_argv, comandos)):
                erros.append(f"{categoria}: commands deve ser uma lista de argv[]")
            elif isinstance(resultados, list):
                if len(comandos) != len(resultados):
                    erros.append(
                        f"{categoria}: commands declara {len(comandos)} comando(s) e "
                        f"command_results traz {len(resultados)} resultado(s)"
                    )
                for i, (comando, resultado) in enumerate(zip(comandos, resultados)):
                    if not isinstance(resultado, dict) or resultado.get("argv") != comando:
                        erros.append(f"{categoria}: command_results[{i}] não corresponde a commands[{i}]")
        if status in {"FAIL", "BLOCKED"}:
            erros.append(f"{categoria}: {status} ({motivo or 'sem motivo'})")
        if status in {"PASS", "N/A"}:
            invalidas = [
                item for item in evidencia if not _evidencia_existe(relatorio, check, item)
            ]
            if invalidas:
                erros.append(
                    f"{categoria}: evidence inexistente ({', '.join(map(str, invalidas))})"
                )

    metricas = relatorio.get("metrics")
    if not isinstance(metricas, dict):
        erros.append("metrics deve ser um objeto com valores mensuráveis")
    else:
        for nome in METRICAS:
            if nome not in metricas:
                erros.append(f"metrics: métrica ausente ({nome})")
        por_categoria = {
            "unit": "unit_pass_rate",
            "gherkin": "gherkin_pass_rate",
            "acceptance": "acceptance_pass_rate",
            "qa": "qa_pass_rate",
            "e2e": "e2e_pass_rate",
            "coverage": "coverage_line_pct",
            "mutation": "mutation_score_pct",
        }
        for categoria, nome in por_categoria.items():
            check = checks.get(categoria, {})
            if check.get("status") == "PASS":
                valor = metricas.get(nome)
                if not _numero_mensuravel(valor):
                    erros.append(f"metrics: {nome} deve ser numérica quando {categoria}=PASS")
                elif valor <= 0:
                    erros.append(f"metrics: {nome} não pode ser zero quando {categoria}=PASS")
        if checks.get("coverage", {}).get("status") == "PASS":
            valor = metricas.get("coverage_branch_pct")
            if not _numero_mensuravel(valor):
                erros.append("metrics: coverage_branch_pct deve ser numérica quando coverage=PASS")
            elif valor <= 0:
                erros.append("metrics: coverage_branch_pct não pode ser zero quando coverage=PASS")
        if checks.get("metrics", {}).get("status") == "PASS" and not any(
            _numero_mensuravel(metricas.get(nome)) for nome in METRICAS
        ):
            erros.append("metrics: PASS exige ao menos uma métrica numérica")
        if checks.get("metrics", {}).get("status") == "PASS":
            for nome in METRICAS_CRITICAS:
                valor = metricas.get(nome)
                if not _numero_mensuravel(valor):
                    erros.append(f"metrics: {nome} deve ser numérica quando metrics=PASS")
                elif valor <= 0:
                    erros.append(f"metrics: {nome} não pode ser zero quando metrics=PASS")
        for categoria in CATEGORIAS:
            check = checks.get(categoria, {})
            if check.get("status") == "PASS":
                for _, motivo in _problemas_threshold_categoria(categoria, check, metricas):
                    erros.append(f"{categoria}: {motivo}")

    return erros


def _argv(command: Any) -> list[str] | None:
    if (
        not isinstance(command, list)
        or not command
        or not all(isinstance(item, str) for item in command)
    ):
        return None
    return command


_MASCARA = "[REDACTED]"
_CREDENCIAL_CURTA = {
    **dict.fromkeys((
        "mysql mysqldump mysqladmin mysqlimport mysqlcheck mysqlshow mysqlslap mysqlsh mariadb "
        "mariadb-dump mariadb-admin mycli sshpass mongo mongosh mongodump mongorestore mongoexport "
        "mongoimport rabbitmqadmin 7z 7za 7zr rar unrar"
    ).split(), "p"),
    **dict.fromkeys("zip unzip sqlcmd bcp isql".split(), "P"),
    **dict.fromkeys(("redis-cli", "valkey-cli"), "a"),
    "curl": "b",
    **dict.fromkeys("ldapsearch ldapadd ldapmodify ldapdelete ldapwhoami".split(), "w"),
}
# No curl, o valor destas opções é obrigatório, mesmo quando parece outra opção.
_CURL = {
    "b": "curl_cookie", "cookie": "curl_cookie",
    **dict.fromkeys(("u", "U", "E", "user", "proxy-user", "cert", "proxy-cert"), "curl_usuario"),
    **dict.fromkeys((
        "pass", "proxy-pass", "tlspassword", "proxy-tlspassword", "oauth2-bearer"
    ), "curl_segredo"),
    **dict.fromkeys((
        "x", "proxy", "preproxy", "proxy1.0", "socks4", "socks4a", "socks5", "socks5-hostname"
    ), "curl_proxy"),
}
# Só opções sem valor podem vir antes da credencial no mesmo grupo.
_OPCAO_CURL = re.compile(
    r"(--(?P<longa>[\w.-]+)(?:=|$)|-[#0-46BGIJLMNORSVZafgijklnpqsv:]*(?P<curta>[uUEbx]))(?P<valor>.*)", re.S
)
# Opções sem valor que podem vir antes da credencial no mesmo grupo, como em `mysql -Npsenha`.
_ANTES_DA_CREDENCIAL = {
    **dict.fromkeys((
        "mysql mysqldump mysqladmin mysqlimport mysqlcheck mysqlshow mysqlslap mariadb mariadb-dump mariadb-admin"
    ).split(), "ABCEGHLNTUXbcfinoqrstvw"),
    "sshpass": "v",
    **dict.fromkeys(("redis-cli", "valkey-cli"), "cx"),
    **dict.fromkeys("ldapsearch ldapadd ldapmodify ldapdelete ldapwhoami".split(), "ALMZcnuvx"),
}
_CONTEINERES = {"docker", "podman", "nerdctl", "docker-compose"}
# Clientes Oracle recebem o login como `usuario/senha@servico`.
_SQL_ORACLE = {"sqlplus", "sqlcl", "sql"}
_ORACLE = _SQL_ORACLE | {"sqlldr", "expdp", "impdp", "exp", "imp", "rman"}
_LOGIN_ORACLE = re.compile(
    r"""((?:userid=|target=|catalog=|auxiliary=)?(?:"(?:[^"]|"")*"|["']?[\w$#.\[\]-]+)/)"""
    r"""("(?:[^"]|"")*"|.+?)(@[^@]*)?""", re.I | re.S,
)
_SEM_CREDENCIAL_CURTA = set((
    "mvn mvnw gradle gradlew pytest npm pnpm yarn bun tsc cargo go git patch find grep egrep rg xargs "
    "cp mkdir tar rsync ssh scp sftp ps ss lsof psql pg_dump pg_restore pg_isready createdb nc nmap "
    "curl wget make sed awk docker podman nerdctl docker-compose kubectl helm az oc buildah skopeo "
    "uv uvx poetry pipenv pdm hatch bundle playwright vitest jest mocha eslint prettier next vite serve "
    "http-server ruff mypy tox nox coverage mutmut stryker tee ls cat echo unshare screen tmux"
).split())
_ENVOLTORIOS = {
    "sudo": "ugpCDhRrTtU", "doas": "uC", "env": "uC", "timeout": "ks", "nice": "n", "ionice": "cnp",
    "stdbuf": "ioe", "nohup": "", "time": "fo", "setsid": "", "command": "", "exec": "a", "xvfb-run": "ns",
    "sshpass": "fdP", "npx": "p", "bunx": "", "python": "WX", "node": "pr", "java": "p", "ruby": "", "perl": "",
    "php": "", "deno": "", "bash": "", "sh": "", "zsh": "",
}


_SEPARA_VALOR = "[&,;]|%(?:26|2[cC]|3[bB]|20)"


def _partes_cookie(conteudo):
    """Valor inteiro e cada trecho entre separadores, com e sem nome, aspas e `=` final, como escrito e decodificado.

    O separador pode vir literal ou codificado (`%26`). Palavra depois de espaço literal só conta com 4 caracteres ou mais.
    """
    partes = {conteudo, urllib.parse.unquote(conteudo)}
    variantes = {re.sub(aspas, "", valor) for valor in partes for aspas in ("$^", r"""[\\"']""")}
    # Também conta o trecho que tem separador codificado dentro (`ALFA%26BETA`).
    trechos = {t for variante in variantes for sep in ("[&,;]", _SEPARA_VALOR) for t in re.split(sep, variante)}
    candidatos = {(0, t) for t in trechos}
    candidatos.update((4 if i else 0, palavra) for t in trechos for i, palavra in enumerate(t.split()))
    for minimo, trecho in candidatos:
        for _ in range(4):  # `a=b=c`: com limite, para o custo não crescer com o quadrado do texto.
            if len(trecho) >= minimo:
                partes |= {trecho, urllib.parse.unquote(trecho)}
            # Nome não tem espaço: em `X status=200`, `200` não é valor de cookie.
            nome = re.match(r"\s*[^\s=%]*(?:%(?!3[dD])[^\s=%]*)*(?:=|%3[dD])", trecho)
            if not nome:
                break
            trecho = trecho[nome.end():]
    partes = {parte.strip() for parte in partes}
    partes |= {parte.strip("\\\"' ") for parte in partes}
    for parte in tuple(partes):
        fim = len(parte)
        while fim:
            if parte[fim - 1] == "=":
                fim -= 1
            elif parte.endswith(("%3d", "%3D"), 0, fim):
                fim -= 3
            else:
                break
        partes.add(parte[:fim])
    # Um sinal solto apagaria os separadores das outras saídas.
    return {p for p in partes if (len(p) > 1 or p.isalnum()) and p.strip("=") and _MASCARA not in p}


_COOKIE = re.compile(r"""(?i)(?P<antes>\\{0,16}["'])?(?P<nome>(?:set-)?cookie)(?P<fecha>\\{0,16}["'])?\s*:\s*(?P<abre>\\{0,16}["'])?""")
# Apóstrofo dentro de palavra (`don't`) não abre aspas.
_ASPA = re.compile(r"""\\.|(?<!\w)'|'(?!\w)|["\n]""")
_SEPARA_COOKIE = "(?:[=&,;]|%(?:26|2[cC]|3[bBdD]|20))"


def _valor_cookie(aspa):
    """Fim do cookie: a aspa em volta do cabeçalho ou, sem ela, o fim da linha."""
    if not aspa:
        return re.compile(r"[^\r\n]+")
    q = aspa[-1]
    if len(aspa) > 1:
        return re.compile(rf"(?:\\{{{len(aspa)},32}}{q}|(?!{re.escape(aspa)})[^\r\n])+")
    # Aspa igual dentro do valor só conta se fechar antes de outro separador: em `sid=A==" -H "X"` ela encerra o cookie.
    return re.compile(
        rf"(?:{_SEPARA_COOKIE}[ \t]*{q}[^{q}\r\n]*{q}(?=[ \t]*(?:{_SEPARA_COOKIE}|[{q}\r\n]|$))|\\[^\r\n]|[^\r\n{q}])+"
    )


_VALOR_COOKIE = {}


def _mascarar_cookies(texto, trocas, ambiguos):
    partes, fim, lido, aberta = [], 0, 0, ""
    for m in _COOKIE.finditer(texto):
        if m.start() < fim:
            continue
        for aspa in _ASPA.finditer(texto, lido, m.start("nome")):
            if aspa[0] == "\n":
                aberta = ""
            elif len(aspa[0]) == 1 and aberta in ("", aspa[0]):
                aberta = "" if aberta else aspa[0]
        lido = inicio = m.end()
        if m["fecha"] and m["abre"]:
            aspa = m["abre"]
        else:
            aspa = "" if m["fecha"] else m["antes"] or aberta
            inicio -= len(m["abre"] or "")
        if aspa not in _VALOR_COOKIE:
            _VALOR_COOKIE[aspa] = _valor_cookie(aspa)
        valor = _VALOR_COOKIE[aspa].match(texto, inicio)
        if not valor:
            continue
        explicita = texto[max(m.start() - 1, 0):m.start()] in ("?", "&") or texto.endswith("--", 0, m.start())
        _registrar(
            valor[0], trocas if explicita or ambiguos is None else ambiguos,
            cookie=True, set_cookie=m["nome"].lower() == "set-cookie",
        )
        partes += [texto[fim:inicio], _MASCARA]
        fim = lido = valor.end()
    return "".join(partes) + texto[fim:]


def _registrar(valor, trocas, *, cookie=False, set_cookie=False):
    campos = valor.split(";") if cookie else [valor]
    # Também há valores de Set-Cookie sem cabeçalho nos argumentos do curl.
    atributos = set_cookie or any(
        campo.strip().lower() in {"secure", "httponly", "partitioned"} for campo in campos[1:]
    )
    variantes = []
    for i, campo in enumerate(campos):
        nome, *resto = re.split("=|%3[dD]" if cookie else "=", campo, maxsplit=1)
        if atributos and i and nome.strip().lower() in {
            "path", "domain", "expires", "max-age", "samesite", "priority",
        }:
            continue
        if cookie:
            for parte in _partes_cookie("".join(resto)):
                trocas.setdefault(parte, _MASCARA)
            variantes += "".join(resto).split()
        variantes.extend(re.findall(r"=([^;&,\s]+)", campo))
    if _MASCARA not in valor:
        if valor:
            trocas.setdefault(valor, _MASCARA)
        variantes += [
            re.sub("^(=|pass:)", "", valor), re.split(r"[&;,\s]", valor)[0],
            valor.rstrip(")]}").strip("\"'"), urllib.parse.unquote(valor),
            urllib.parse.quote(valor, safe=""),
        ]
        # Cada palavra de uma senha com espaços pode reaparecer sozinha; em cookie, `Path` e `Secure` são atributos.
        if not cookie or ";" not in valor:
            palavras = valor.split()
            variantes += palavras
            if not cookie and len(palavras) > 1:
                variantes += re.split(r"[&;,\s]+", valor) + [re.sub(r"^\W+|\W+$", "", p) for p in palavras]
    for variante in variantes:
        if len(variante) >= 4 and _MASCARA not in variante:
            trocas.setdefault(variante, _MASCARA)


def _ocultar(texto, trocas):
    if not trocas:
        return texto
    padrao = "|".join(
        # `-pAbc123` é a única forma colada que não se confunde com texto comum.
        re.escape(chave) if len(chave) >= 8 else rf"(?:(?<!\w)|(?<=(?<![\w-])-[pP])){re.escape(chave)}(?!\w)"
        for chave in sorted(trocas, key=len, reverse=True)
    )
    return re.sub(padrao, lambda m: trocas[m[0]], texto)


def _ocultar_argumento(arg, trocas):
    """Senha curta colada (`-pAbc123`) oculta o argumento inteiro; na saída, isso apagaria palavras comuns."""
    publico = _ocultar(arg, trocas)
    resto = publico.replace(_MASCARA, "\0")
    return _MASCARA if any(4 <= len(chave) < 8 and chave in resto for chave in trocas) else publico


_RESULTADO = re.compile(
    r"(?i)\s*(?:pass(?:ed)?|fail(?:ed)?|errors?|skipped|ok|true|false|none|null|\d{1,5})[.,;:)\]}]?\s*"
)


def _coletar_segredos(texto, segredos):
    """Filtra resultados só quando a origem do valor é ambígua."""
    ambiguos = {}
    _mascarar_texto(texto, segredos, saida=True, ambiguos=ambiguos)
    for chave, troca in ambiguos.items():
        if not _RESULTADO.fullmatch(chave):
            segredos.setdefault(chave, troca)


def _chave_sensivel(nome, valor=""):
    if nome.lower().startswith("--no-"):
        return False
    nome = re.sub(r"([a-z])([A-Z])", r"\1_\2", nome.lstrip("-")).lower()
    if nome in ("pwd", "oldpwd") and valor.startswith(("/", "~", "$")):
        return False
    if nome.endswith("pass"):
        return not nome.endswith(("bypass", "compass", "surpass", "trespass"))
    return bool(re.search(
        r"(?:passwords?[123]?|passwd|passphrase|senha|secret|token|cookie|credentials?|authorization|bearer|"
        r"(?:api|access|private|secret|signing|encryption|auth)[_-]?key|pwd)$", nome
    ))


_PASS_TESTE = re.compile(r"(?:[ \t]*--- )?PASS:[ \t]+")


def _mascarar_texto(texto, trocas, saida=False, ambiguos=None):
    if _tem_url_ambigua(texto):
        _registrar_url_ambigua(texto, trocas)

    def substituir(m):
        valor = m["valor"]
        grupos = m.groupdict()
        if _MASCARA in valor or (
            "nome" in grupos and not _chave_sensivel(m["nome"], valor)
        ):
            return m[0]
        anterior = m.string[m.start() - 1] if m.start() else " "
        # Na saída de teste, "PASS: TestX" e "pass=12" são resultado, não senha.
        if saida and grupos.get("nome", "").lower() == "pass" and not m["aspas"]:
            if valor.isdecimal() and (anterior.isspace() or anterior in "(["):
                return m[0]
            if (anterior, valor[-1:]) in {("(", ")"), ("[", "]")} and valor[:-1].isdecimal():
                return m[0]
            inicio_linha = m.string.rfind("\n", 0, m.start()) + 1
            if _PASS_TESTE.fullmatch(m.string, inicio_linha, m.start("valor")):
                return m[0]
        # Só a origem desta captura pode confirmar uma credencial.
        # O padrão de Authorization começa depois do "--".
        explicita = (
            m[0].startswith("://") or anterior in "?&"
            or (grupos.get("aspas") and not _RESULTADO.fullmatch(valor))
            or grupos.get("nome", "").startswith("--")
            or ("nome" not in grupos and m.string.endswith("--", 0, m.start()))
        )
        destino = trocas if explicita or ambiguos is None else ambiguos
        cookie = grupos.get("nome", "").lower().endswith("cookie")
        set_cookie = grupos.get("nome", "").lower().endswith("set-cookie")
        _registrar(valor, destino, cookie=cookie, set_cookie=set_cookie)
        if saida and grupos.get("aspas") and not (cookie and ";" in valor):
            palavras = valor.split()
            for palavra in palavras:
                # Um `-` ou `/` solto apagaria os separadores das outras saídas.
                if len(palavra) >= 4 or (explicita and (len(palavra) > 1 or palavra.isalnum())):
                    _registrar(palavra, destino)
                    if explicita and len(palavras) > 1:
                        limpa = re.sub(r"^\W+|\W+$", "", palavra)
                        if limpa != palavra and (len(limpa) > 1 or limpa.isalnum()):
                            _registrar(limpa, destino)
        inicio = m.start("valor") - m.start()
        return m[0][:inicio] + _MASCARA + m[0][inicio + len(valor):]

    def numerada(m):
        valor = m[0][len(m[1]):]
        if _MASCARA in valor:
            return m[0]
        _registrar(valor.strip("\"'"), trocas)
        return m[1] + _MASCARA

    # Cada padrão começa em ponto fixo ou início de palavra: sem isso o custo é quadrático.
    padroes = (
        r"""://[^:/@\s'"]*:(?P<valor>[^/\s'"]+|(?!\d{1,5}/)(?=.{1,4096}@)[^@\s'"]{1,4096})@""",
        r"""://(?P<valor>[^:/@\s'"]{20,})@""",
        r"""(?i)(?:authorization["']?\s*[:=]\s*["']?(?:(?:bearer|basic|token|digest|apikey)\s+)?|\bbearer\s+)(?P<valor>[^\s'";,]+)""",
        None,  # Cookie: tem fim próprio, ver `_mascarar_cookies`.
        r"""(?<![\w.+/-])(?P<nome>[\w.+/-]*(?i:pass|passwords?[123]?|passwd|passphrase|senha|secret|token|cookie|credentials?|key|pwd))"""
        r"""["']?\s*[:=](?!//)\s*(?P<aspas>["'])?(?P<valor>(?(aspas)(?:\\.|[^\\])*?|[^\s&;,"']+))(?(aspas)(?P=aspas))""",
        r"\b(?P<valor>(?:(?:sk[_-]|gh[pousr]_|github_pat_|glpat-)[\w-]{12,}|(?:xox[bpars]|xapp|AKIA|ASIA)[\w-]{10,}))",
    )

    # A senha entre aspas é registrada inteira antes que outro padrão troque um trecho dela (`"a Bearer b"`).
    for m in re.finditer(padroes[4], texto):
        if m["aspas"]:
            substituir(m)
    texto = _SENHA_NUMERADA.sub(numerada, texto)
    for padrao in padroes:
        texto = re.sub(padrao, substituir, texto) if padrao else _mascarar_cookies(texto, trocas, ambiguos)
    return texto


_PALAVRA = re.compile(r"""[;&|()<>\n`]|(?:"(?:\\.|[^"\\])*"|'[^']*'|\\.|[^\s;&|()<>`"'\\])+|["'\\]""")


def _mascarar_shell(texto, trocas):
    partes, grupo = [], []

    def fechar():
        valores = [valor for _, valor in grupo]
        for (indice, valor), novo in zip(grupo, _mascarar_argv(valores, trocas)):
            if valor != novo:
                partes[indice] = shlex.quote(novo) if " " in novo else novo
        grupo.clear()

    # Registra antes de separar: sem as aspas, strings vizinhas virariam um valor só.
    ambigua = _tem_url_ambigua(texto)
    if "://" in texto or re.search("[\"']", texto):
        _mascarar_texto(texto, trocas)
        # O & da URL com opção numerada não separa comandos; separada, ela mostraria parte da senha.
        texto = re.sub(r"""://[^\s'"]+""", lambda m: _SENHA_NUMERADA.sub(r"\1[REDACTED]", m[0]), texto)
    fim = 0
    for m in _PALAVRA.finditer(texto):
        partes.extend((texto[fim:m.start()], m[0]))
        fim = m.end()
        if m[0] in ";&|()<>\n`":
            fechar()
        else:
            try:
                valor, = shlex.split(m[0])
            except ValueError:
                valor = m[0]
            grupo.append((len(partes) - 1, valor))
    fechar()
    texto = _mascarar_texto("".join(partes) + texto[fim:], trocas)
    # A aspa pode fechar a URL ou ser parte da senha: as credenciais já foram registradas, oculta tudo.
    return _MASCARA if ambigua else texto


def _mascarar_livre(arg, trocas):
    inicio = 0
    for m in re.finditer("=", arg):
        nome = arg[inicio:m.start()]
        if not re.fullmatch(r"[\w.:/+-]+", nome):
            break
        inicio = m.end()
        if _chave_sensivel(nome, arg[inicio:]):
            _registrar(arg[inicio:], trocas, cookie=nome.lower().endswith("cookie"))
            return arg[:inicio] + _MASCARA
    if re.search(r"\s", arg):
        return _mascarar_shell(arg, trocas)
    return _mascarar_texto(arg, trocas)


def _usuario(valor, trocas, programa):
    usuario, sep, senha = valor.partition(":")
    if not sep or (programa != "curl" and re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", valor)):
        return _mascarar_texto(valor, trocas)
    if not senha:
        if len(usuario) < 16:
            return valor
        _registrar(usuario, trocas)
        return _MASCARA + ":"
    _registrar(senha, trocas)
    return usuario + ":" + _MASCARA


def _valor_curl(valor, tipo, trocas):
    if tipo in ("curl_segredo", "curl_cookie"):
        _registrar(valor, trocas, cookie=tipo == "curl_cookie")
        return _MASCARA
    if tipo == "curl_proxy":
        # Sem separar o protocolo, `http://ana@host` pareceria `usuario:senha@host`.
        protocolo = re.match(r"(?:[\w+.-]+://)?", valor)[0]
        if m := re.fullmatch(r"([^:@/]*:)(.+)(@[^@]*)", valor[len(protocolo):], re.S):
            _registrar(m[2], trocas)
            return protocolo + m[1] + _MASCARA + m[3]
    if tipo == "curl_usuario":
        # Registra a senha original antes de o texto ser transformado.
        _usuario(valor, trocas, "curl")
    valor = _mascarar_texto(valor, trocas)
    return _usuario(valor, trocas, "curl") if tipo == "curl_usuario" else valor


def _mascarar_argv(argv, trocas):
    programa = espera = ""
    posicao, login = True, False
    espera_login_oracle = False
    saida = []
    for arg in argv:
        modo, espera = espera, ""
        novo = arg
        nome, igual, valor = arg.partition("=")
        letra = arg[1:2]
        aceita_usuario = programa not in {"docker", "podman", "nerdctl", "docker-compose", "kubectl", "git"}
        admin_mysql = programa in {"mysqladmin", "mariadb-admin"}
        destino_mysql = admin_mysql and (
            arg in {"--host", "--socket"} or re.fullmatch(f"-[{_ANTES_DA_CREDENCIAL[programa]}]*[hS]", arg)
        )
        # Sem valor colado, -p e --password pedem a senha interativamente.
        if (admin_mysql and (modo == "porta" or (modo == "segredo" and re.fullmatch(r"--password[123]?", saida[-1])))
                and (arg == "password" or destino_mysql)):
            modo = ""
        if modo == "senha_posicional" or (modo == "porta" and programa == "sshpass"):
            # A senha é obrigatória mesmo quando parece outra opção.
            modo = "segredo"
        elif arg.startswith("-") and modo == "usuario" and (
            ":" not in arg or (igual and re.fullmatch(r"--[\w.-]+", nome))
            or letra == _CREDENCIAL_CURTA.get(programa)
        ):
            modo = ""
        elif modo in ("segredo", "porta", "incerto") and arg.startswith("-"):
            # Uma opção booleana pode preceder outra que recebe credenciais.
            if (nome in ("--user", "--proxy-user", "--auth")
                    or (nome.startswith("--") and _chave_sensivel(nome, valor))
                    or (len(arg) == 2 and (letra in "pPuU" or letra == _CREDENCIAL_CURTA.get(programa)))
                    or (modo in ("porta", "incerto") and re.fullmatch(r"-[a-zA-Z]", arg))):
                modo = ""
            elif not igual and _chave_sensivel(nome):
                # Ambíguo: pode ser tanto uma senha como uma opção de um hífen.
                espera = "segredo"
        if modo in ("segredo", "porta", "usuario", "incerto") or modo.startswith("curl_") or (modo and not arg.startswith("-")):
            if modo == "shell":
                novo = _mascarar_shell(arg, trocas)
            elif modo.startswith("curl_"):
                novo = _valor_curl(arg, modo, trocas)
            elif modo == "usuario":
                novo = _usuario(arg, trocas, programa)
            elif modo == "proprio" or (modo == "incerto" and re.fullmatch(r"\d{1,5}", arg)):
                novo = _mascarar_livre(arg, trocas)
            else:
                _registrar(arg, trocas, cookie=modo == "segredo" and saida[-1].lower().endswith("cookie"))
                novo = _MASCARA
        elif arg == "--":
            posicao = True
        elif (espera_login_oracle and programa in _SQL_ORACLE
              and arg.upper() in {"-C", "-M", "-R", "-CLOUDCONFIG", "-NAME"}):
            espera = "proprio"
        elif (not posicao and programa in _ORACLE
              and (espera_login_oracle or (programa not in _SQL_ORACLE
                                           and igual and nome.lower() in {"userid", "target", "catalog", "auxiliary"}))
              and (login_oracle := _LOGIN_ORACLE.fullmatch(arg))):
            espera_login_oracle = False
            inicio, senha, servico = login_oracle.groups()
            if senha.startswith('"') and senha.endswith('"'):
                _registrar(senha[1:-1], trocas)
            _registrar(senha, trocas)
            novo = inicio + _MASCARA + (servico or "")
        elif not arg.startswith("-") or arg == "-":
            if not (igual and (arg == "=" or re.fullmatch(r"\w+", nome))):
                espera_login_oracle = programa == "rman" and arg.lower() in {"target", "catalog", "auxiliary"}
            novo = _mascarar_livre(arg, trocas)
            base = re.split(r"[/\\]", arg)[-1].lower()
            base = re.sub(r"\d+(?:\.\d+)*$", "", re.sub(r"\.(exe|cmd|bat)$", "", base))
            if admin_mysql and arg == "password":
                espera = "senha_posicional"
            elif posicao and (re.match(r"\w+=", arg) or (
                programa == "timeout" and re.fullmatch(r"\d+(\.\d+)?[smhd]?", arg)
            )):
                pass
            elif posicao or (base in _CREDENCIAL_CURTA and (
                not re.search(r"[/\\]", arg) or re.match(r"^(?:[A-Za-z]:)?[/\\]", arg)
            )):
                programa, login = base, False
                posicao = programa in _ENVOLTORIOS
                espera_login_oracle = programa in _ORACLE
            elif saida[-1:] == ["set"] and _chave_sensivel(arg):
                espera = "segredo"
            elif arg == "login":
                login = True
            elif arg in ("run", "exec") and programa in {"uv", "poetry", "pipenv", "pdm", "hatch", "bundle", "pnpm"}:
                posicao = True
        elif programa in {"bash", "sh", "zsh"} and re.fullmatch(r"-[a-zA-Z]*c", arg):
            espera = "shell"
        elif programa == "curl" and (opcao := _OPCAO_CURL.fullmatch(arg)) and (
            tipo := _CURL.get(opcao["longa"] or opcao["curta"])
        ):
            if opcao["valor"] or arg.endswith("="):
                novo = opcao[1] + _valor_curl(opcao["valor"], tipo, trocas)
            else:
                espera = tipo
        elif aceita_usuario and nome in ("--user", "--proxy-user", "--auth"):
            if igual:
                novo = nome + "=" + _usuario(valor, trocas, programa)
            else:
                espera = "usuario"
        elif programa in _ANTES_DA_CREDENCIAL and (grupo := re.match(
            f"-[{_ANTES_DA_CREDENCIAL[programa]}]+{_CREDENCIAL_CURTA[programa]}", arg
        )):
            if grupo.end() == len(arg):
                espera = "porta" if _CREDENCIAL_CURTA[programa] == "p" else "segredo"
            else:
                _registrar(arg[grupo.end():], trocas)
                novo = grupo[0] + _MASCARA
        elif destino_mysql:
            espera = "proprio"
        elif programa in _CONTEINERES and arg == "--name":
            espera = "proprio"  # Um nome como mysql não inicia o cliente.
        elif arg.startswith("--") or (_chave_sensivel(nome, valor) and letra != _CREDENCIAL_CURTA.get(programa)):
            if not igual and _chave_sensivel(nome):
                espera = "segredo"
            else:
                novo = _mascarar_livre(arg, trocas)
        elif letra in _ENVOLTORIOS.get(programa, ""):
            if len(arg) == 2:
                espera = "proprio"
        elif letra == _CREDENCIAL_CURTA.get(programa) or (login and letra == "p"):
            if len(arg) == 2:
                espera = "porta" if letra == "p" and not login else "segredo"
            else:
                _registrar(arg[2:].removeprefix("="), trocas)
                novo = arg[:2] + _MASCARA
        elif letra in "pP" and programa not in _SEM_CREDENCIAL_CURTA and programa not in _ENVOLTORIOS and programa not in _CREDENCIAL_CURTA:
            if len(arg) == 2:
                espera = "incerto"
            elif not re.fullmatch(r"[a-z][a-z-]*|\d+", arg[2:]):
                _registrar(arg[2:].removeprefix("="), trocas)
                novo = arg[:2] + _MASCARA
        elif programa in _ENVOLTORIOS and arg == "-u":
            pass  # `python -u script`: a opção não recebe valor.
        elif aceita_usuario and (re.fullmatch(r"-[a-zA-Z]*[uU]", arg) or (
            programa in ("http", "https") and arg == "-a"
        )):
            espera = "usuario"
        elif aceita_usuario and re.match(r"^-[uU][\w.@+-]+:", arg):
            novo = arg[:2] + _usuario(arg[2:], trocas, programa)
        else:
            novo = _mascarar_livre(arg, trocas)
        if _tem_url_ambigua(arg):
            _mascarar_texto(arg, trocas)
            novo = _MASCARA
        if arg and novo != arg:
            trocas.setdefault(arg, novo)
        saida.append(novo)
    return saida


def _argv_publico(argv, trocas):
    publico = [_ocultar_argumento(item, trocas) for item in _mascarar_argv(argv, trocas)]
    # A senha da URL ambígua pode se repetir em outro argumento: nenhum deles é seguro.
    return [_MASCARA] if any(map(_tem_url_ambigua, argv)) else publico


def _comandos_publicos(comandos, gerais, coleta=False):
    def publicar(item):
        trocas = {} if coleta else gerais.copy()
        if _argv(item):
            publico = _argv_publico(item, trocas)
        elif isinstance(item, str):
            publico = _ocultar(_mascarar_shell(item, trocas), trocas)
        else:
            return "[comando inválido]"
        if coleta:
            gerais.update(trocas)
        return publico

    if _argv(comandos) or not isinstance(comandos, list):
        return publicar(comandos)
    return [publicar(item) for item in comandos]


def _saidas_publicas(argv, stdout, stderr, trocas, limite=_LIMITE_SAIDA):
    """URL ambígua no comando ou em uma das saídas oculta o argv e as duas saídas."""
    if argv == [_MASCARA] or any(map(_tem_url_ambigua, (stdout, stderr))):
        return {"argv": [_MASCARA], "stdout": _MASCARA, "stderr": _MASCARA}
    return {"stdout": _redigir(_ocultar(stdout, trocas), limite), "stderr": _redigir(_ocultar(stderr, trocas), limite)}


def _executar_comando(command: list[str], root: Path, timeout: float, trocas=None, segredos_saida=None) -> dict[str, Any]:
    inicio = time.monotonic()
    trocas = dict(trocas or {})
    base: dict[str, Any] = {"argv": _argv_publico(command, trocas)}
    # No plano, só cortar depois de ocultar segredos descobertos em comandos posteriores.
    limite = None if segredos_saida is not None else _LIMITE_SAIDA
    try:
        # start_new_session cria um grupo próprio para o comando: no timeout o
        # killpg derruba também os netos (forks do Maven/PIT), não só o filho direto.
        processo = subprocess.Popen(
            command,
            cwd=root,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            shell=False,
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        base.update(returncode=None, error=f"comando não encontrado: {exc}")
    except OSError as exc:
        # Sem permissão de execução ou formato inválido: falha do comando, não do gate.
        base.update(returncode=None, error=f"comando não executado: {exc}")
    else:
        try:
            stdout, stderr = processo.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            # Windows não tem os.killpg (e ignora start_new_session): mata só o filho.
            if hasattr(os, "killpg"):
                try:
                    os.killpg(processo.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    processo.kill()
            else:
                processo.kill()
            try:
                stdout, stderr = processo.communicate(timeout=5.0)
            except subprocess.TimeoutExpired:
                # Neto que saiu do grupo (setsid próprio) pode segurar o pipe:
                # fechar os pipes destrava em vez de esperar o neto terminar.
                for stream in (processo.stdout, processo.stderr):
                    if stream is not None:
                        stream.close()
                stdout, stderr = "", ""
            base.update(
                returncode=None,
                error=f"timeout após {timeout:.1f}s",
                **_saidas_publicas(base["argv"], stdout or "", stderr or "", trocas, limite),
            )
        else:
            base.update(
                returncode=processo.returncode,
                **_saidas_publicas(base["argv"], stdout, stderr, trocas, limite),
            )
        if segredos_saida is not None:
            for texto in (stdout, stderr):
                if texto:
                    _coletar_segredos(texto, segredos_saida)
    if "error" in base:
        base["error"] = _ocultar(base["error"], trocas)
    base["duration_s"] = round(time.monotonic() - inicio, 3)
    return base


def executar_plano(
    plano: dict[str, Any], root: str | Path | None = None, timeout: float = 900.0
) -> dict[str, Any]:
    """Executa os comandos declarados e devolve um relatório verificável."""

    relatorio = copy.deepcopy(plano)
    raiz = Path(root or plano.get("project_root") or ".").resolve()
    if not isinstance(relatorio.get("metrics"), dict):
        relatorio["metrics"] = {}
    metricas = relatorio["metrics"]
    metricas.update(dict.fromkeys(METRICAS))
    gerais = {}
    segredos_saida = {}
    for check in plano["checks"].values():
        _comandos_publicos(check.get("commands", []), gerais, coleta=True)
    for categoria, check in relatorio["checks"].items():
        check["command_results"] = []
        check["commands"] = _comandos_publicos(plano["checks"][categoria].get("commands", []), gerais)

    for categoria in CATEGORIAS:
        check = relatorio["checks"].get(categoria, {})
        if check.get("applicable") is False:
            check["status"] = "N/A"
            continue
        comandos = plano["checks"].get(categoria, {}).get("commands")
        if not comandos:
            check["status"] = "BLOCKED"
            check["reason"] = "nenhum comando foi declarado"
            continue
        if not isinstance(comandos, list) or not all(map(_argv, comandos)):
            check["status"] = "BLOCKED"
            check["reason"] = "commands deve ser uma lista de argv[]"
            continue
        try:
            resultados, antes = _executar_bloco(comandos, raiz, categoria, timeout, gerais, segredos_saida)
        except _LinkRelatorio as erro:
            check["status"] = "BLOCKED"
            check["reason"] = str(erro)
            continue
        check["command_results"] = resultados
        # A saída com URL ambígua oculta também o argv, que precisa ser igual nos dois campos.
        check["commands"] = [list(item["argv"]) for item in resultados]
        if any(item.get("returncode") != 0 for item in resultados):
            check["status"] = "FAIL"
            check["reason"] = "um ou mais comandos falharam; consulte command_results"
            continue
        if categoria in _TAXAS:
            metricas[_TAXAS[categoria]] = 100.0
        if categoria in _METRICAS_BLOCO:
            medidas = _medir(raiz, categoria, antes)
            metricas.update(medidas)
            faltam = [nome for nome in _METRICAS_BLOCO[categoria] if nome not in medidas]
            if faltam:
                check["status"] = "BLOCKED"
                check["reason"] = (
                    f"faltam medições da execução atual ({', '.join(faltam)}): "
                    "relatório ausente, antigo, ilegível ou fora do projeto"
                )
                continue
        check["status"] = "PASS"

    for categoria in CATEGORIAS:
        check = relatorio["checks"].get(categoria, {})
        if check.get("status") == "PASS":
            problemas = _problemas_threshold_categoria(
                categoria, check, relatorio.get("metrics", {})
            )
            if problemas:
                tipos = {tipo for tipo, _ in problemas}
                check["status"] = "BLOCKED" if tipos & {"invalid", "missing"} else "FAIL"
                check["reason"] = "; ".join(motivo for _, motivo in problemas)
            else:
                check["status"] = "PASS"
                check["evidence"] = list(
                    dict.fromkeys([*check.get("evidence", []), "command_results"])
                )
    relatorio["finished_at"] = _agora()
    # A credencial pode surgir depois de um comando que já imprimiu a senha.
    def ocultar_saidas(valor, ocultar=_ocultar):
        if isinstance(valor, dict):
            return {k: ocultar_saidas(v, ocultar) for k, v in valor.items()}
        if isinstance(valor, list):
            return [ocultar_saidas(v, ocultar) for v in valor]
        return ocultar(valor, segredos_saida) if isinstance(valor, str) else valor

    # Senha comum (`postgres`) não pode estragar o caminho de um arquivo que existe:
    # sem ele, um relatório válido seria reprovado por falta de evidência.
    def ocultar_evidencia(check, item):
        if not isinstance(item, str):
            return ocultar_saidas(item)
        caminho, sep, trecho = item.partition("#")
        if "://" in caminho or not _evidencia_existe(relatorio, check, item):
            return ocultar_saidas(item)
        return caminho + sep + ocultar_saidas(trecho)

    if segredos_saida:
        if "scope" in relatorio:
            relatorio["scope"] = ocultar_saidas(relatorio["scope"])
        for check in relatorio["checks"].values():
            for campo in ("commands", "reason"):
                if campo in check:
                    ocultar = _ocultar_argumento if campo == "commands" else _ocultar
                    check[campo] = ocultar_saidas(check[campo], ocultar)
            if isinstance(check.get("evidence"), list):
                check["evidence"] = [ocultar_evidencia(check, item) for item in check["evidence"]]
            elif "evidence" in check:
                check["evidence"] = ocultar_saidas(check["evidence"])
            for resultado in check["command_results"]:
                for campo in ("argv", "error"):
                    if campo in resultado:
                        ocultar = _ocultar_argumento if campo == "argv" else _ocultar
                        resultado[campo] = ocultar_saidas(resultado[campo], ocultar)
    for check in relatorio["checks"].values():
        for resultado in check["command_results"]:
            for campo in ("stdout", "stderr"):
                if campo in resultado:
                    resultado[campo] = _ocultar(resultado[campo], segredos_saida)[-_LIMITE_SAIDA:]
    return relatorio


def _ler_json(caminho: Path) -> dict[str, Any]:
    valor = json.loads(caminho.read_text(encoding="utf-8"))
    if not isinstance(valor, dict):
        raise ValueError("o JSON raiz deve ser um objeto")
    return valor


def _escrever_json(caminho: Path, valor: dict[str, Any]) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(json.dumps(valor, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Quality gate universal para agentes")
    subparsers = parser.add_subparsers(dest="acao", required=True)

    prepare = subparsers.add_parser("prepare", help="cria plano com todas as categorias")
    prepare.add_argument("--root", default=".")
    prepare.add_argument("--output", default="quality-gate.json")

    run = subparsers.add_parser("run", help="executa os argv declarados no plano")
    run.add_argument("--plan", default="quality-gate.json")
    run.add_argument("--root", default=None)
    run.add_argument("--output", default="quality-gate-result.json")
    run.add_argument("--timeout", type=float, default=900.0)

    verify = subparsers.add_parser("verify", help="bloqueia relatório incompleto ou com falha")
    verify.add_argument("--report", default="quality-gate-result.json")
    return parser


def main() -> int:
    args = _parser().parse_args()
    try:
        if args.acao == "prepare":
            _escrever_json(Path(args.output), novo_plano(args.root))
            print(f"QUALITY_GATE_PLAN: {args.output}")
            return 0
        if args.acao == "run":
            relatorio = executar_plano(_ler_json(Path(args.plan)), args.root, args.timeout)
            _escrever_json(Path(args.output), relatorio)
            erros = validar_relatorio(relatorio)
            print(f"QUALITY_GATE_REPORT: {args.output}")
            if erros:
                for erro in erros:
                    print(f"BLOCK: {erro}", file=sys.stderr)
                return 1
            return 0
        erros = validar_relatorio(_ler_json(Path(args.report)))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"QUALITY_GATE_ERROR: {exc}", file=sys.stderr)
        return 2
    if erros:
        for erro in erros:
            print(f"BLOCK: {erro}", file=sys.stderr)
        return 1
    print("QUALITY_GATE: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
