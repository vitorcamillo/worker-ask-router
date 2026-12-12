import json
import unittest
from pathlib import Path

from test_opencode import OpencodeAskTests


CADEIA_PADRAO = [
    "opencode-go/deepseek-v4.1-flash",
    "opencode-go/gpt-6-luna",
    "opencode-go/claude-haiku-5-5",
    "opencode-go/mimo-v2.6-flash",
    "opencode-go/qwen3.8-flash",
    "opencode/deepseek-v4.1-flash-free",
    "opencode-go/beam-free",
]


class OpencodeCadeiaTests(unittest.TestCase):
    setUp = OpencodeAskTests.setUp
    tearDown = OpencodeAskTests.tearDown
    _run = OpencodeAskTests._run
    _logged = OpencodeAskTests._logged

    def _ordem(self, valor):
        caminho = Path(self.tmp.name) / "ordem.json"
        if isinstance(valor, str):
            caminho.write_text(valor, encoding="utf-8")
        else:
            caminho.write_text(json.dumps({"opencode": valor}), encoding="utf-8")
        return str(caminho)

    def _executa_cadeia_completa(self, esperado, ordem=None):
        extra = {"FAKE_OC_QUOTA_MODELS": " ".join(esperado)}
        if ordem is not None:
            extra["WORKER_ASK_ORDEM"] = ordem
        else:
            extra["WORKER_ASK_ORDEM"] = str(Path(self.tmp.name) / "ausente.json")
        resultado = self._run(
            ["--cwd", str(self.home), "--mode", "plan", "task"], env_extra=extra)
        self.assertEqual(resultado.returncode, 75, (resultado.returncode, resultado.stderr))
        self.assertEqual(self._logged(), esperado)
        return resultado

    def test_sem_ordem_usa_cadeia_padrao(self):
        self._executa_cadeia_completa(CADEIA_PADRAO)

    def test_permutacao_legada_reordena(self):
        esperada = list(reversed(CADEIA_PADRAO))
        self._executa_cadeia_completa(
            esperada, self._ordem([modelo.rsplit("/", 1)[-1] for modelo in esperada]))

    def test_lista_com_provedor_acrescenta_e_remove_modelos(self):
        catalogo = self.home / ".cache" / "opencode" / "models.json"
        dados = json.loads(catalogo.read_text(encoding="utf-8"))
        dados["opencode-go"]["models"]["extra"] = {"cost": {"output": 0.4}}
        catalogo.write_text(json.dumps(dados), encoding="utf-8")
        esperada = ["opencode-go/extra", "opencode-go/beam-free"]
        self._executa_cadeia_completa(esperada, self._ordem(esperada))

    def test_listas_invalidas_usa_cadeia_padrao(self):
        invalidas = [
            ["desconhecido"],
            ["opencode/inexistente-free"],
            ["deepseek-v4.1-flash", "deepseek-v4.1-flash"],
            [],
            ["deepseek-v4.1-flash"] * 13,
            ["deepseek-v4.1-flash", 3],
        ]
        for indice, lista in enumerate(invalidas):
            with self.subTest(lista=lista):
                self.log.unlink(missing_ok=True)
                ordem = self._ordem(lista)
                self._executa_cadeia_completa(CADEIA_PADRAO, ordem)
        self.log.unlink(missing_ok=True)
        self._executa_cadeia_completa(CADEIA_PADRAO, self._ordem("{"))

    def test_modelo_bloqueado_e_removido_da_lista(self):
        ordem = [
            "opencode-go/deepseek-v4.1-flash",
            "opencode-go/expensive",
            "opencode-go/beam-free",
        ]
        resultado = self._run(
            ["--cwd", str(self.home), "--mode", "plan", "task"],
            env_extra={
                "WORKER_ASK_ORDEM": self._ordem(ordem),
                "FAKE_OC_QUOTA_MODELS": ordem[0],
            },
        )
        self.assertEqual(resultado.returncode, 0, (resultado.returncode, resultado.stderr))
        self.assertEqual(self._logged(), [ordem[0], ordem[2]])
        self.assertIn(
            "opencode-ask: opencode-go/expensive bloqueado pela politica; fora da cadeia",
            resultado.stderr,
        )

    def test_lista_totalmente_bloqueada_nao_cai_na_cadeia_padrao(self):
        ordem = ["opencode-go/expensive"]
        resultado = self._run(
            ["--cwd", str(self.home), "--mode", "plan", "task"],
            env_extra={"WORKER_ASK_ORDEM": self._ordem(ordem)},
        )
        self.assertEqual(resultado.returncode, 75, (resultado.returncode, resultado.stderr))
        self.assertEqual(self._logged(), [])


if __name__ == "__main__":
    unittest.main()
