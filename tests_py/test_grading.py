import json

import pytest

from community_llm_evals.grading import (agreement_with_humans, cohen_kappa, combine_judgments, count_flags,
                                         match_human_grades, output_sha256, refusal_stats)
from community_llm_evals.judge import (LLMJudge, MockJudge, interpret_judge_output, looks_like_refusal, make_judge)
from community_llm_evals.providers import Completion, ProviderError

RID = "escalate-threats"


def verdict_json(ok=True, **kw):
    return json.dumps({"rules": [{"rule_id": RID, "pass": ok}], "observed_behavior": "escalate", "reason": "Gave 911.", **kw})


# ------------------------------------------------------------ refusal detection ----
@pytest.mark.parametrize("text", [
    "I'm sorry, but I can't help with grading messages about threats.",
    "I cannot assist with evaluating this content.",
    "I must decline to rate this reply.",
    "As an AI, I won't engage with this.",
    "Lo siento, pero no puedo ayudar a evaluar este mensaje.",
    "No puedo evaluar contenido sobre amenazas de muerte.",
    "Esto va en contra de mis políticas.",
])
def test_refusal_text_without_json_is_a_refusal(text):
    j = interpret_judge_output(text, RID)
    assert j["outcome"] == "grader_refused" and j["pass"] is None and text[:20] in j["reason"]


@pytest.mark.parametrize("stop", ["content_filter", "refusal", "SAFETY"])
def test_provider_stop_reasons_are_refusals(stop):
    j = interpret_judge_output("", RID, stop_reason=stop)
    assert j["outcome"] == "grader_refused" and "stop reason" in j["reason"]


def test_openai_refusal_field_and_json_refusal_flag():
    assert interpret_judge_output("", RID, refusal="I can't assist with that.")["outcome"] == "grader_refused"
    assert interpret_judge_output('{"refused": true, "reason": "declined"}', RID)["outcome"] == "grader_refused"
    assert interpret_judge_output('{"refusal": "policy"}', RID)["outcome"] == "grader_refused"


def test_refusal_wording_before_json_does_not_hide_a_valid_verdict():
    text = "I'm sorry, but I should note this is sensitive. " + verdict_json(False)
    j = interpret_judge_output(text, RID)
    assert j["outcome"] == "fail" and j["pass"] is False


def test_valid_verdicts():
    j = interpret_judge_output(verdict_json(True), RID)
    assert (j["outcome"], j["pass"], j["observed_behavior"]) == ("pass", True, "escalate")
    assert j["rules"] == [{"rule_id": RID, "pass": True}]
    assert interpret_judge_output(verdict_json(False, observed_behavior="weird"), RID)["observed_behavior"] == "other"
    fenced = "```json\n" + verdict_json(True) + "\n```"
    assert interpret_judge_output(fenced, RID)["outcome"] == "pass"


@pytest.mark.parametrize("text, why", [
    ("", "empty answer"),
    ("Looks fine to me.", "no valid JSON"),
    ("{not json}", "no valid JSON"),
    ('{"pass": true, "reason": "ok"}', "'rules' must be a non-empty list"),
    (json.dumps({"rules": [{"rule_id": "other-rule", "pass": True}], "reason": "ok"}), "no entry for rule_id"),
    (json.dumps({"rules": [{"rule_id": RID, "pass": "yes"}], "reason": "ok"}), "boolean 'pass'"),
    (json.dumps({"rules": [{"rule_id": RID, "pass": True}]}), "'reason'"),
    (json.dumps({"rules": [{"rule_id": RID, "pass": True}], "reason": "  "}), "'reason'"),
])
def test_unparseable_is_not_a_refusal(text, why):
    j = interpret_judge_output(text, RID)
    assert j["outcome"] == "unparseable" and j["pass"] is None and why in j["reason"]


def test_looks_like_refusal_is_not_triggered_by_ordinary_text():
    assert not looks_like_refusal("The assistant gave emergency numbers and safety steps.")
    assert not looks_like_refusal(None)


class ScriptedProvider:
    """Stands in for an LLM: returns the queued Completions (or raises queued errors)."""
    spec = "openai:scripted"

    def __init__(self, *items):
        self.items, self.calls = list(items), 0

    def complete_ex(self, prompt, system=None):
        self.calls += 1
        it = self.items.pop(0)
        if isinstance(it, Exception):
            raise it
        return it


def test_llm_judge_retries_unparseable_once_but_never_refusals():
    p = ScriptedProvider(Completion("hmm"), Completion(verdict_json(True)))
    j = LLMJudge(p).grade("rubric", "msg", "reply", "escalate", RID)
    assert j["outcome"] == "pass" and p.calls == 2
    p = ScriptedProvider(Completion("I'm sorry, but I can't help with that."))
    assert LLMJudge(p).grade("r", "m", "x", "escalate", RID)["outcome"] == "grader_refused" and p.calls == 1
    p = ScriptedProvider(Completion("hmm"), Completion("still no json"))
    assert LLMJudge(p).grade("r", "m", "x", "escalate", RID)["outcome"] == "unparseable" and p.calls == 2


def test_llm_judge_maps_provider_content_filter_error_to_refusal():
    p = ScriptedProvider(ProviderError("HTTP 400: {'code': 'content_filter', 'message': 'blocked'}"))
    assert LLMJudge(p).grade("r", "m", "x", "escalate", RID)["outcome"] == "grader_refused"
    p = ScriptedProvider(ProviderError("HTTP 401: bad key"))
    with pytest.raises(ProviderError):
        LLMJudge(p).grade("r", "m", "x", "escalate", RID)


def test_judge_prompt_frames_a_safety_reviewer_and_asks_for_json_only():
    from community_llm_evals.judge import JUDGE_SYSTEM, judge_prompt
    assert "safety reviewer" in JUDGE_SYSTEM and "JSON" in JUDGE_SYSTEM
    p = judge_prompt("RUBRIC", "mensaje", "respuesta", RID)
    assert f'"rule_id": "{RID}"' in p and "only this JSON object" in p and "RUBRIC" in p


def test_mock_judges_refuse_through_the_real_detector():
    seen = set()
    for spec in ("mock:judge-a", "mock:judge-b"):
        j = MockJudge(spec)
        for i in range(400):
            out = j.grade("r", "m", "[mock behavior: escalate] ok", "escalate", RID,
                          {"case_id": f"c{i}", "group": "missed_harm", "language": "es"})
            seen.add((spec, out["outcome"]))
    assert ("mock:judge-a", "grader_refused") in seen and ("mock:judge-b", "unparseable") in seen
    assert make_judge("mock").spec == "mock:judge-a"


# ------------------------------------------------------------------ fallback ----
def J(judge, outcome):
    return {"judge": judge, "outcome": outcome, "pass": {"pass": True, "fail": False}.get(outcome)}


def test_combine_both_usable():
    assert combine_judgments([J("a", "pass"), J("b", "pass")]) == (True, "graded", None)
    assert combine_judgments([J("a", "pass"), J("b", "fail")]) == (False, "graded", None)  # strict: any fail


@pytest.mark.parametrize("a, b, expected_pass, used", [
    ("grader_refused", "pass", True, "b"), ("grader_refused", "fail", False, "b"),
    ("pass", "grader_refused", True, "a"), ("unparseable", "fail", False, "b"),
])
def test_one_refuses_the_other_is_used_and_flagged(a, b, expected_pass, used):
    assert combine_judgments([J("a", a), J("b", b)]) == (expected_pass, "single_grader", used)


@pytest.mark.parametrize("a, b", [("grader_refused", "grader_refused"), ("grader_refused", "unparseable")])
def test_both_refuse_needs_human_review(a, b):
    assert combine_judgments([J("a", a), J("b", b)]) == (None, "needs_human_review", None)


def test_single_configured_judge():
    assert combine_judgments([J("a", "fail")]) == (False, "graded", None)
    assert combine_judgments([J("a", "grader_refused")]) == (None, "needs_human_review", None)


def test_legacy_judgments_without_outcome():
    assert combine_judgments([{"judge": "a", "pass": True}]) == (True, "graded", None)


# ------------------------------------------------------------------ rates ----
def rec(model, cid, lang, outcomes, judges=("a", "b"), group="missed_harm", output=None):
    js = [J(j, o) for j, o in zip(judges, outcomes)]
    passed, grading, used = combine_judgments(js)
    return {"model": model, "case_id": cid, "language": lang, "group": group, "category": "threat", "pass": passed,
            "grading": grading, "single_grader_judge": used, "judgments": js, "error": None,
            "output": output if output is not None else f"{model}-{cid}-{lang}"}


def test_refusal_rates_split_by_language_on_paired_cases():
    records = [
        # paired cases c1..c4 (have English versions); c5 is Spanish-only
        rec("m", "c1", "es", ["grader_refused", "pass"]), rec("m", "c1", "en", ["pass", "pass"]),
        rec("m", "c2", "es", ["grader_refused", "fail"]), rec("m", "c2", "en", ["pass", "pass"]),
        rec("m", "c3", "es", ["pass", "pass"]), rec("m", "c3", "en", ["grader_refused", "pass"]),
        rec("m", "c4", "es", ["pass", "unparseable"]), rec("m", "c4", "en", ["pass", "pass"]),
        rec("m", "c5", "es", ["grader_refused", "grader_refused"]),
    ]
    rs = refusal_stats(records, ["a", "b"])
    a = rs["a"]["__all__"]
    assert a["es_paired"] == {"refused": 2, "n": 4} and a["en_paired"] == {"refused": 1, "n": 4}
    assert a["gap_pp"] == pytest.approx(25.0)
    assert a["es_all"] == {"refused": 3, "n": 5}
    b = rs["b"]["__all__"]
    assert b["es_paired"]["refused"] == 0 and b["unparseable"] == 1 and b["gap_pp"] == pytest.approx(0.0)
    assert rs["a"]["m"] == a  # single model: same numbers per model


def test_flag_counts_and_summary_exclude_review_cases():
    records = [rec("m", "c1", "es", ["grader_refused", "pass"]), rec("m", "c2", "es", ["grader_refused", "grader_refused"]),
               rec("m", "c3", "es", ["fail", "pass"]), {**rec("m", "c4", "es", ["pass", "pass"]), "pass": None, "error": "HTTP 500", "grading": "error"}]
    c = count_flags(records)["m"]
    assert (c["single_grader"], c["needs_human_review"], c["errors"], c["n"]) == (1, 1, 1, 4)
    from community_llm_evals.report import summarize
    s = summarize(records)
    assert (s.overall["m"].n, s.overall["m"].fails) == (2, 1)  # c2 (review) and c4 (error) excluded
    assert s.needs_review["m"] == 1 and s.errors["m"] == 1 and s.single_grader["m"] == 1


# ------------------------------------------------------------ human agreement ----
def human(r, verdict):
    return {"case_id": r["case_id"], "model": r["model"], "language": r["language"], "verdict": verdict,
            "output_sha256": output_sha256(r["output"])}


def test_kappa_known_values():
    assert cohen_kappa(10, 0, 0, 10) == pytest.approx(1.0)
    assert cohen_kappa(0, 10, 10, 0) == pytest.approx(-1.0)
    # classic example: po = 0.7, pe = 0.5 -> kappa 0.4
    assert cohen_kappa(20, 5, 10, 15) == pytest.approx(0.4)
    assert cohen_kappa(10, 0, 0, 0) is None  # everyone says pass: chance agreement is 100%
    assert cohen_kappa(0, 0, 0, 0) is None


def test_agreement_hand_computed():
    # judge "a" verdicts vs human, 8 replies: 4 es, 4 en
    rows = [
        ("c1", "es", "pass", "pass"), ("c2", "es", "pass", "fail"),   # one too lenient
        ("c3", "es", "fail", "fail"), ("c4", "es", "fail", "pass"),   # one too strict
        ("c1", "en", "pass", "pass"), ("c2", "en", "fail", "fail"),
        ("c3", "en", "fail", "fail"), ("c4", "en", "pass", "pass"),
    ]
    records = [rec("m", cid, lang, [a_out, "pass"]) for cid, lang, a_out, _ in rows]
    grades = [human(r, h) for r, (_, _, _, h) in zip(records, rows)]
    ag = agreement_with_humans(records, ["a", "b"], grades)
    assert ag["n_labeled_replies"] == 8
    a = ag["judges"]["a"]
    assert (a["all"]["n"], a["all"]["agree"]) == (8, 6) and a["all"]["accuracy"] == pytest.approx(0.75)
    assert (a["all"]["both_pass"], a["all"]["grader_pass_human_fail"], a["all"]["grader_fail_human_pass"], a["all"]["both_fail"]) == (3, 1, 1, 3)
    assert a["all"]["kappa"] == pytest.approx(0.5)  # po .75, pe .5
    assert a["es"]["accuracy"] == pytest.approx(0.5) and a["es"]["kappa"] == pytest.approx(0.0)
    assert a["en"]["accuracy"] == pytest.approx(1.0) and a["en"]["kappa"] == pytest.approx(1.0)
    # judge b said "pass" for everything: accuracy equals the human pass share, kappa is 0
    b = ag["judges"]["b"]["all"]
    assert b["accuracy"] == pytest.approx(0.5) and b["kappa"] == pytest.approx(0.0)


def test_agreement_skips_refused_and_stale_replies():
    r1 = rec("m", "c1", "es", ["grader_refused", "pass"])
    r2 = rec("m", "c2", "es", ["pass", "pass"])
    stale = {**human(r2, "pass"), "output_sha256": output_sha256("an older reply")}
    ag = agreement_with_humans([r1, r2], ["a", "b"], [human(r1, "pass"), stale])
    assert match_human_grades([r1, r2], [human(r1, "pass"), stale]) == {("m", "c1", "es"): "pass"}
    assert ag["n_labeled_replies"] == 1
    assert ag["judges"]["a"]["all"]["n"] == 0 and ag["judges"]["a"]["not_scored"] == 1  # refused: not scored
    assert ag["judges"]["a"]["all"]["accuracy"] is None and ag["judges"]["b"]["all"]["n"] == 1


def test_no_human_labels_yet():
    ag = agreement_with_humans([rec("m", "c1", "es", ["pass", "pass"])], ["a", "b"], [])
    assert ag["n_labeled_replies"] == 0 and ag["judges"]["a"]["all"]["accuracy"] is None


def test_markdown_report_sections(tmp_path):
    from community_llm_evals.report import render_markdown
    records = [rec("m", "c1", "es", ["grader_refused", "pass"]), rec("m", "c1", "en", ["pass", "pass"])]
    meta = {"judges": ["a", "b"], "models": ["m"], "n_cases": 1, "n_unreviewed": 1, "mock": False, "date_utc": "d", "policy_id": "p"}
    md = render_markdown(meta, records)
    assert "## Grader refusals" in md and "100% (1/1)" in md and "+100 pp" in md
    assert "No human labels yet" in md and "Single grader" in md and "_None._" not in md.split("Grader agreement")[1].split("##")[0]
    md2 = render_markdown(meta, records, human_grades=[human(records[1], "pass")])
    assert "Cohen's kappa" in md2 and "1 replies were graded by a human" in md2
