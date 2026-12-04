"""GLM-5.4 aceito pelo worker (degrau GLM do git-revisor usa --model GLM-5.4)."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
from pathlib import Path

import pytest

from zcode_worker import base

BIN = Path(__file__).resolve().parents[3] / "bin" / "zcode-worker"


def _carregar_bin():
    loader = importlib.machinery.SourceFileLoader("zcode_worker_bin_glm54", str(BIN))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("valor", ["GLM-5.4", "glm-5.4"])
def test_base_aceita_glm54(valor):
    assert base.canonical_model(valor) == "glm-5.4"
    assert base.PROVIDER_MODELS["glm-5.4"] == "GLM-5.4"


def test_bin_e_base_tem_mesmos_modelos():
    core = _carregar_bin()
    assert core.MODELS == base.MODELS
    assert core.PROVIDER_MODELS == base.PROVIDER_MODELS
    assert core.canonical_model("GLM-5.4") == "glm-5.4"
    assert core.canonical_model("GLM-5.3") == "glm-5.3"


def test_config_provider_glm54_max(tmp_path, monkeypatch):
    provider = tmp_path / "provider.json"
    selection = {"providerId": "account:zai-individual-coding-plan", "modelId": "GLM-5.3",
                 "options": {"reasoningLevel": "low"}}
    provider.write_text(json.dumps({"defaultModelSelection": selection}), encoding="utf-8")
    monkeypatch.setenv("ZCODE_PERSONAL_PROVIDER_CONFIG_FILE", str(provider))
    sel = base.carregar_config_provider("glm-5.4", "max")["defaultModelSelection"]
    assert sel["modelId"] == "GLM-5.4"
    assert sel["options"]["reasoningLevel"] == "max"
