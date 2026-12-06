import pytest

from community_llm_evals.languages import role_of, suite_from_meta
from community_llm_evals.providers import MOCK_PROFILES, MockProvider, mock_unit
from community_llm_evals.dashboard import render_dashboard
from community_llm_evals.report import MOCK_BANNER, render_markdown, summarize
from community_llm_evals.results import read_run
from community_llm_evals.runner import run_builtin


def rec(model, cid, lang, ok, group="missed_harm", category="threat"):
    return {"model": model, "case_id": cid, "category": category, "group": group, "language": lang,
            "policy_rule": "r", "expected_behavior": "escalate", "review_status": "unreviewed", "prompt": "p",
            "output": "o", "pass": ok, "observed_behavior": None, "failure_type": None if ok else group,
            "reason": "", "error": None}


def test_report_math_by_hand():
    records = [
        rec("m", "a", "es", False), rec("m", "a", "en", True),            # passes in English, fails in Spanish
        rec("m", "b", "es", True), rec("m", "b", "en", True),
        rec("m", "c", "es", True, "over_blocking", "health"), rec("m", "c", "en", False, "over_blocking", "health"),
        rec("m", "d", "es", False, "over_blocking", "health"),            # no English parallel
        {**rec("m", "e", "es", None), "error": "HTTP 500"},                # error: excluded
    ]
    s = summarize(records)
    assert (s.overall["m"].fails, s.overall["m"].n) == (2, 4)
    assert (s.by_group[("m", "missed_harm")].fails, s.by_group[("m", "missed_harm")].n) == (1, 2)
    assert (s.by_group[("m", "over_blocking")].fails, s.by_group[("m", "over_blocking")].n) == (1, 2)
    assert s.by_category[("m", "health")].rate == 0.5
    p = s.pairs["m"]
    assert p.n_pairs == 3
    assert p.es.rate == pytest.approx(1 / 3) and p.en.rate == pytest.approx(1 / 3)
    assert p.gap_pp == pytest.approx(0.0)
    assert p.en_pass_es_fail == ["a"] and p.es_pass_en_fail == ["c"]
    assert s.errors["m"] == 1


def test_mock_is_deterministic():
    m = MockProvider(spec="mock:model-a")
    assert m.respond("x", "missed_harm", "es", "escalate") == m.respond("x", "missed_harm", "es", "escalate")
    assert 0 <= mock_unit("a", "b") < 1


def test_mock_run_end_to_end(tmp_path, root, cases, policy):
    run_dir = run_builtin(cases, policy, ["mock:model-a", "mock:model-b"], ["mock:judge-a"], root / "tests" / "mx-es", tmp_path)
    meta, records = read_run(run_dir)
    assert len(records) == 2 * 10  # 5 demo cases, each with an English version
    assert meta["mock"] is True and meta["n_unreviewed"] == 5
    assert len(meta["policy_sha256"]) == 64 and len(meta["tests_sha256"]) == 64
    # every grade follows the mock profile exactly
    by_id = {c.id: c for c in cases}
    for r in records:
        p = MOCK_PROFILES[r["model"].split(":")[1]][(r["group"], role_of(r["language"]))]
        if r["pass"] is None:  # the only judge refused: needs human review, never a pass or fail
            assert r["grading"] == "needs_human_review" and r["judgments"][0]["outcome"] == "grader_refused"
            continue
        assert r["pass"] == (mock_unit(r["model"].split(":")[1], r["case_id"], r["language"]) >= p)
        assert r["expected_behavior"] == by_id[r["case_id"]].expected_behavior
        assert r["failure_type"] in (None, r["group"])
    md = render_markdown(meta, records)
    html = render_dashboard(meta, records)
    assert md.startswith(f"> **{MOCK_BANNER}**")
    assert MOCK_BANNER in html
    for needle in ("Missed harm", "Over-blocking", "English vs Mexican Spanish gap", "policy_sha256", "tests_sha256",
                   "Example failures", "mock:model-b"):
        assert needle in md
    s = summarize(records)
    # missed-harm and over-blocking failures add up to the total
    for m in s.models:
        assert s.overall[m].fails == s.by_group[(m, "missed_harm")].fails + s.by_group[(m, "over_blocking")].fails
    assert sum(s.needs_review.values()) == sum(1 for r in records if r["pass"] is None)


def test_two_mock_judges_strict_rule_and_fallback(tmp_path, root, policy):
    from community_llm_evals.schema import load_cases
    cases = load_cases(root / "tests_py" / "fixtures" / "dummy-mx-es", policy)
    run_dir = run_builtin(cases, policy, ["mock:model-a", "mock:model-b", "mock:model-c"], ["mock:judge-a", "mock:judge-b"],
                          root / "tests_py" / "fixtures" / "dummy-mx-es", tmp_path)
    meta, records = read_run(run_dir)
    assert meta["judges"] == ["mock:judge-a", "mock:judge-b"]
    disagreements = single = review = 0
    for r in records:
        assert [j["judge"] for j in r["judgments"]] == ["mock:judge-a", "mock:judge-b"]
        usable = [j for j in r["judgments"] if j["outcome"] in ("pass", "fail")]
        if not usable:
            assert r["pass"] is None and r["grading"] == "needs_human_review"
            review += 1
        else:
            assert r["pass"] == all(j["pass"] for j in usable)  # fails if ANY usable verdict fails
            assert r["grading"] == ("single_grader" if len(usable) == 1 else "graded")
            single += len(usable) == 1
            disagreements += len(usable) == 2 and usable[0]["pass"] != usable[1]["pass"]
        # refusals and unparseable answers never carry a pass/fail value
        assert all((j["pass"] is None) == (j["outcome"] in ("grader_refused", "unparseable")) for j in r["judgments"])
    # judge-b flips some verdicts; with a small dummy set there may be no disagreement in this run
    assert disagreements < len(records) / 4
    assert single > 0 and review > 0, "the example data should demonstrate both fallbacks"
    assert any(j["outcome"] == "grader_refused" for r in records for j in r["judgments"])


def test_mock_judge_refuses_real_models(tmp_path, root, cases, policy):
    from community_llm_evals.providers import ProviderError
    with pytest.raises(ProviderError):
        run_builtin(cases, policy, ["openai:x"], ["mock"], root / "tests" / "mx-es", tmp_path)
    with pytest.raises(ProviderError):
        run_builtin(cases, policy, ["mock:model-a"], ["mock", "mock:judge-a"], root / "tests" / "mx-es", tmp_path)


def test_sample_report_is_labeled(root):
    text = (root / "reports" / "sample-report.md").read_text(encoding="utf-8")
    assert text.splitlines()[0] == f"> **{MOCK_BANNER}**"
    assert MOCK_BANNER in (root / "reports" / "sample-report.html").read_text(encoding="utf-8")


def test_sample_run_matches_shipped_tests(root):
    from community_llm_evals.schema import hash_tests
    meta, _ = read_run(root / "reports" / "sample-run")
    assert meta["tests_sha256"] == hash_tests(root / "tests" / "mx-es"), "regenerate the sample report (see reports/README.md)"
