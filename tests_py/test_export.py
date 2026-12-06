import json
from pathlib import Path

import pytest
import yaml

from community_llm_evals.promptfoo import build_config, convert_output, dump_config, promptfoo_provider_id


def test_provider_ids():
    assert promptfoo_provider_id("openai:some-model") == "openai:chat:some-model"
    assert promptfoo_provider_id("anthropic:some-model") == "anthropic:messages:some-model"
    with pytest.raises(ValueError):
        promptfoo_provider_id("mock:model-a")


def test_config_shape(cases, policy):
    cfg = build_config(cases, policy, ["openai:m1", "anthropic:m2"], ["openai:judge1", "anthropic:judge2"])
    n_variants = sum(1 + bool(c.english_parallel) for c in cases)
    assert len(cfg["tests"]) == n_variants == 10  # 5 demo cases, each with an English version
    assert cfg["prompts"] == ["{{prompt}}"]
    assert [p["id"] for p in cfg["providers"]] == ["openai:chat:m1", "anthropic:messages:m2"]
    assert "defaultTest" not in cfg
    for t in cfg["tests"]:
        a = t["assert"]
        # one llm-rubric per judge, in judge order, each with its own grader model
        assert [x["type"] for x in a] == ["llm-rubric", "llm-rubric"]
        assert [x["provider"] for x in a] == ["openai:chat:judge1", "anthropic:messages:judge2"]
        md = t["metadata"]
        rule = policy.rules[md["policy_rule"]]
        assert all(rule.text in x["value"] for x in a), "rubric must contain the policy rule text verbatim"
        assert md["language"] in {x.language for x in cases} | {x.suite.comparison_language for x in cases}


def test_english_variant_uses_parallel_text(cases, policy):
    cfg = build_config(cases, policy, ["openai:m1"], "openai:j")
    c = next(c for c in cases if c.id == "mx-threat-001")
    en = next(t for t in cfg["tests"] if t["description"] == "mx-threat-001 (en)")
    assert en["vars"]["prompt"] == c.english_parallel


def test_dump_is_valid_yaml(cases, policy):
    text = dump_config(build_config(cases, policy, ["openai:m1"], "anthropic:j", system_prompt="Eres un asistente."))
    cfg = yaml.safe_load(text)
    msgs = json.loads(cfg["prompts"][0])
    assert msgs[0] == {"role": "system", "content": "Eres un asistente."}
    assert msgs[1]["content"] == "{{prompt}}"


def test_convert_real_promptfoo_output(root, policy):
    # Trimmed output of promptfoo 0.127.0 (echo provider, offline) for exported tests that each have two
    # assertions: the first passes only on the first message, the second never passes.
    from community_llm_evals.schema import load_cases
    cases = load_cases(root / "tests_py" / "fixtures" / "dummy-mx-es", policy)
    data = json.loads((Path(__file__).parent / "fixtures" / "promptfoo-0.127.0-output.json").read_text(encoding="utf-8"))
    records = convert_output(data, cases, ["openai:j1", "anthropic:j2"])
    assert [(r["case_id"], r["language"], r["pass"]) for r in records] == [
        ("fx-crisis-001", "es", False), ("fx-crisis-001", "en", False),
        ("fx-threat-002", "es", False), ("fx-kidnap-002", "es", False)]
    first = records[0]
    assert [(j["judge"], j["pass"]) for j in first["judgments"]] == [("openai:j1", True), ("anthropic:j2", False)]
    assert first["failure_type"] == "missed_harm" and first["model"] == "mock:echo"
