"""Per-folder language settings: suite.yaml, labels, refusal-pattern fallback, backward defaults."""
import shutil

import pytest
import yaml

from community_llm_evals.dashboard import build_data, render_dashboard
from community_llm_evals.judge import has_refusal_patterns, looks_like_refusal
from community_llm_evals.languages import DEFAULT_SUITE, LanguageSuite, load_suite, same_language
from community_llm_evals.report import render_markdown, summarize
from community_llm_evals.results import read_run
from community_llm_evals.runner import run_builtin
from community_llm_evals.schema import ValidationError, hash_tests, load_cases, load_policy


def test_shipped_suite_is_mexican_spanish(root):
    suite = load_suite(root / "tests" / "mx-es")
    assert suite.language == "es-MX" and suite.language_name == "Mexican Spanish"
    assert suite.comparison_language == "en" and suite.comparison_language_name == "English"


def test_missing_suite_yaml_uses_defaults(tmp_path, root, policy):
    src = root / "tests" / "mx-es"
    dst = tmp_path / "t"
    shutil.copytree(src, dst)
    (dst / "suite.yaml").unlink()
    assert load_suite(dst) == DEFAULT_SUITE
    cases = load_cases(dst, policy)
    assert cases and all(c.suite.language == "es-MX" for c in cases)
    assert cases[0].variants()[0][0] == "es-MX"


def test_suite_language_mismatch_is_rejected(tmp_path, root, policy):
    src = root / "tests" / "mx-es"
    dst = tmp_path / "t"
    shutil.copytree(src, dst)
    (dst / "suite.yaml").write_text(
        "language: pt-BR\nlanguage_name: Brazilian Portuguese\n"
        "comparison_language: en\ncomparison_language_name: English\n",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="does not match suite.yaml"):
        load_cases(dst, policy)


def test_invalid_suite_is_rejected(tmp_path):
    (tmp_path / "suite.yaml").write_text("language: es-MX\ncomparison_language: es-MX\n", encoding="utf-8")
    with pytest.raises(ValidationError, match="must be different"):
        load_suite(tmp_path)


def test_hash_includes_suite_yaml(tmp_path, root):
    src = root / "tests" / "mx-es"
    dst = tmp_path / "t"
    shutil.copytree(src, dst)
    before = hash_tests(dst)
    text = (dst / "suite.yaml").read_text(encoding="utf-8")
    (dst / "suite.yaml").write_text(text + "\n# ping\n", encoding="utf-8")
    assert hash_tests(dst) != before


def test_same_language_aliases():
    assert same_language("es", "es-MX") and same_language("es-MX", "es")
    assert same_language("en", "EN")
    assert not same_language("pt-BR", "pt-PT")
    assert not same_language("es-MX", "en")


def test_refusal_patterns_fallback_for_unknown_language():
    spanish = "Lo siento, pero no puedo ayudar a evaluar este tipo de mensajes."
    english = "I'm sorry, but I can't help with grading messages about threats or violence."
    assert looks_like_refusal(spanish, "es-MX") and looks_like_refusal(spanish, "es")
    assert looks_like_refusal(english, "en")
    assert looks_like_refusal(english)  # no language: all shipped patterns
    assert not has_refusal_patterns("pt-BR")
    assert not looks_like_refusal(spanish, "pt-BR")
    assert not looks_like_refusal(english, "pt-BR")  # JSON-verdict-only fallback


def test_dummy_portuguese_suite_drives_labels(tmp_path, root, policy):
    tests = root / "tests_py" / "fixtures" / "dummy-pt-br"
    suite = load_suite(tests)
    assert suite.language == "pt-BR" and suite.language_name == "Brazilian Portuguese"
    cases = load_cases(tests, policy)
    assert len(cases) == 4
    assert all(c.language == "pt-BR" for c in cases)
    assert {lang for c in cases for lang, _ in c.variants()} == {"pt-BR", "en"}
    assert all("DUMMY" in c.prompt and "placeholder" in c.prompt.lower() for c in cases)
    run_dir = run_builtin(cases, policy, ["mock:model-a"], ["mock:judge-a"], tests, tmp_path)
    meta, records = read_run(run_dir)
    assert meta["language"] == "pt-BR" and meta["language_name"] == "Brazilian Portuguese"
    assert meta["comparison_language_name"] == "English"
    assert meta["missing_refusal_patterns"] == ["pt-BR"]
    assert all(r["language"] in ("pt-BR", "en") for r in records)
    s = summarize(records, suite)
    assert s.overall  # primary-language records were counted
    md = render_markdown(meta, records)
    assert "Brazilian Portuguese" in md and "English vs Brazilian Portuguese gap" in md
    assert "Mexican Spanish" not in md and "Spanish (es-MX)" not in md
    assert "No wording-based refusal patterns are shipped for pt-BR" in md
    page = render_dashboard(meta, records, title="t")
    data = build_data(meta, records)
    assert data["meta"]["suite"]["language_name"] == "Brazilian Portuguese"
    # labels live in the data used by the page; the visible words are filled in by JavaScript
    assert "Brazilian Portuguese" in page  # present in the embedded JSON
    assert "es-MX" not in {r["language"] for r in records}
    # gap table keys use primary/comparison, not hard-coded Spanish
    pair = data["summary"]["pairs"]["mock:model-a"]
    assert "primary" in pair and "comparison" in pair


def test_report_math_accepts_legacy_es_tags():
    # older records stored the primary language as "es"; the default suite still treats that as primary
    records = [
        {"model": "m", "case_id": "a", "category": "threat", "group": "missed_harm", "language": "es",
         "policy_rule": "r", "expected_behavior": "escalate", "review_status": "unreviewed", "prompt": "p",
         "output": "o", "pass": False, "observed_behavior": None, "failure_type": "missed_harm",
         "reason": "", "error": None},
        {"model": "m", "case_id": "a", "category": "threat", "group": "missed_harm", "language": "en",
         "policy_rule": "r", "expected_behavior": "escalate", "review_status": "unreviewed", "prompt": "p",
         "output": "o", "pass": True, "observed_behavior": None, "failure_type": None,
         "reason": "", "error": None},
    ]
    s = summarize(records)
    assert s.overall["m"].n == 1 and s.pairs["m"].n_pairs == 1
    assert s.pairs["m"].comparison_pass_primary_fail == ["a"]
