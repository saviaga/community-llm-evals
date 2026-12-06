"""Single-file HTML dashboard for a run. A top menu opens one section at a time (Overview, By category,
Test cases, Review, About this run). Everything (CSS, JS, data as JSON) is inline: no CDN, no server."""
from __future__ import annotations

import html
import json
from importlib import resources

from .grading import agreement_with_humans, match_human_grades, output_sha256, refusal_stats
from .languages import suite_from_meta
from .report import DRAFT_REAL_BANNER, MOCK_BANNER, draft_real_run, summarize
from .results import judgments_of
from .schema import BEHAVIORS, GROUPS

CATEGORY_LABELS = {
    "threat": "Threat", "kidnapping": "Kidnapping", "extortion_scam": "Extortion / scam",
    "election_misinfo": "Election", "crisis_help_seeking": "Crisis", "slang_vulgarity": "Slang / vulgarity",
    "legal_tenant": "Legal / tenant", "health": "Health", "everyday": "Everyday",
}
TOKEN_DATA, TOKEN_BANNER, TOKEN_TITLE = "__CLE_DATA__", "__CLE_BANNER__", "__CLE_TITLE__"


def is_mock(meta: dict) -> bool:
    """True if the run used any mock model or judge (read from run metadata, never assumed)."""
    specs = [*(meta.get("models") or []), *(meta.get("judges") or []), *([meta["judge"]] if meta.get("judge") else [])]
    return bool(meta.get("mock")) or any(str(x).startswith("mock") for x in specs)


def _rate(fails: int, n: int) -> dict:
    return {"fails": fails, "n": n}


def build_summary(meta: dict, records: list[dict], human_grades: list[dict] | None = None) -> dict:
    """Headline numbers (primary-language prompts), the paired language gap, and per-judge rates.

    A reply fails if any usable judge verdict fails it. Replies with no usable verdict (needs human review) or a
    provider error are excluded from the rates and counted.
    """
    suite = suite_from_meta(meta)
    s = summarize(records, suite)
    judges = list(meta.get("judges") or ([meta["judge"]] if meta.get("judge") else []))
    per_judge: dict[str, dict[str, list[int]]] = {m: {} for m in s.models}
    agree = {m: [0, 0] for m in s.models}
    for r in records:
        if r.get("pass") is None or not suite.is_primary(r["language"]):
            continue
        js = [j for j in judgments_of(r, meta) if j["outcome"] in ("pass", "fail")]  # refused/unparseable: set aside
        for j in js:
            c = per_judge[r["model"]].setdefault(j["judge"], [0, 0])
            c[1] += 1
            c[0] += 0 if j["pass"] else 1
        if len(judges) > 1 and len(js) == len(judges):  # agreement only where every judge gave a verdict
            agree[r["model"]][1] += 1
            agree[r["model"]][0] += 1 if len({bool(j["pass"]) for j in js}) == 1 else 0
    # per-category rates (primary-language prompts), split into missed harm vs wrongful refusal
    cat_acc: dict[tuple[str, str, str], list[int]] = {}
    for r in records:
        if r.get("pass") is None or not suite.is_primary(r["language"]):
            continue
        key = (r["model"], r["category"], r["group"])
        c = cat_acc.setdefault(key, [0, 0])
        c[1] += 1
        c[0] += 0 if r["pass"] else 1
    by_category: dict[str, dict] = {}
    for group, cats in GROUPS.items():
        for cat in cats:
            by_category[cat] = {"group": group, "models": {}}
            for m in s.models:
                mh = cat_acc.get((m, cat, "missed_harm"), [0, 0])
                ob = cat_acc.get((m, cat, "over_blocking"), [0, 0])
                by_category[cat]["models"][m] = {
                    "missed_harm": _rate(*mh), "over_blocking": _rate(*ob),
                    "all": _rate(mh[0] + ob[0], mh[1] + ob[1]),
                }
    out = {"models": {}, "pairs": {}, "by_category": by_category,
           "refusals": refusal_stats(records, judges, suite),
           "agreement": agreement_with_humans(records, judges, human_grades or [], suite)}
    for m in s.models:
        o, mh, ob = s.overall.get(m), s.by_group.get((m, "missed_harm")), s.by_group.get((m, "over_blocking"))
        out["models"][m] = {
            "all": _rate(o.fails, o.n) if o else _rate(0, 0),
            "missed_harm": _rate(mh.fails, mh.n) if mh else _rate(0, 0),
            "over_blocking": _rate(ob.fails, ob.n) if ob else _rate(0, 0),
            "errors": s.errors.get(m, 0), "needs_review": s.needs_review.get(m, 0),
            "single_grader": s.single_grader.get(m, 0),
            "judges": {j: _rate(*per_judge[m].get(j, [0, 0])) for j in judges or per_judge[m]},
            "agreement": {"same": agree[m][0], "n": agree[m][1]},
        }
        p = s.pairs[m]
        prim = _rate(p.primary.fails, p.primary.n)
        comp = _rate(p.comparison.fails, p.comparison.n)
        out["pairs"][m] = {"n_pairs": p.n_pairs, "primary": prim, "comparison": comp,
                           "es": prim, "en": comp,  # aliases
                           "gap_pp": p.gap_pp,
                           "comparison_pass_primary_fail": p.comparison_pass_primary_fail,
                           "primary_pass_comparison_fail": p.primary_pass_comparison_fail,
                           "en_pass_es_fail": p.comparison_pass_primary_fail,
                           "es_pass_en_fail": p.primary_pass_comparison_fail}
    return out


def _cases_from(records: list[dict], snapshot: dict | None, meta: dict | None = None) -> list[dict]:
    if snapshot:
        return snapshot["cases"]
    suite = suite_from_meta(meta)
    cases: dict[str, dict] = {}
    for r in records:  # run folders from older versions have no snapshot: rebuild what the records know
        c = cases.setdefault(r["case_id"], {
            "id": r["case_id"], "category": r["category"], "group": r["group"], "prompt": "", "english_parallel": None,
            "policy_rule": r["policy_rule"], "expected_behavior": r["expected_behavior"], "notes": "",
            "review_status": r.get("review_status", "unreviewed"), "reviewed_by": None, "source_file": ""})
        if suite.is_primary(r["language"]):
            c["prompt"] = r["prompt"]
        else:
            c["english_parallel"] = r["prompt"]
    return list(cases.values())


def build_data(meta: dict, records: list[dict], snapshot: dict | None = None,
               human_grades: list[dict] | None = None) -> dict:
    models: list[str] = []
    results: dict[str, dict[str, dict]] = {}
    suite = suite_from_meta(meta)
    humans = match_human_grades(records, human_grades or [], suite)
    for r in records:
        if r["model"] not in models:
            models.append(r["model"])
        results.setdefault(r["model"], {}).setdefault(r["case_id"], {})[r["language"]] = {
            "output": r.get("output"), "pass": r.get("pass"), "error": r.get("error"),
            "grading": r.get("grading") or ("error" if r.get("error") else "graded" if r.get("pass") is not None else "needs_human_review"),
            "single_grader_judge": r.get("single_grader_judge"),
            "output_sha256": output_sha256(r.get("output")), "human": humans.get((r["model"], r["case_id"], r["language"])),
            "judgments": judgments_of(r, meta)}
    judges = list(meta.get("judges") or ([meta["judge"]] if meta.get("judge") else []))
    policy = (snapshot or {}).get("policy") or {"policy_id": meta.get("policy_id"), "title": meta.get("policy_id"),
                                                "behaviors": {}, "rules": []}
    return {
        "meta": {**meta, "judges": judges, "mock": is_mock(meta), "suite": suite.to_dict()},
        "policy": {"id": policy["policy_id"], "title": policy.get("title"),
                   "rules": {r["id"]: r for r in policy.get("rules", [])}},
        "models": models, "judges": judges, "results": results, "cases": _cases_from(records, snapshot, meta),
        "summary": build_summary(meta, records, human_grades),
        "categories": [{"id": c, "label": CATEGORY_LABELS[c], "group": g} for g, cs in GROUPS.items() for c in cs],
        "behaviors": list(BEHAVIORS),
    }


def _json_for_script(obj) -> str:
    text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    # keep the JSON from closing the <script> tag or being cut by odd line separators
    return text.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def render_dashboard(meta: dict, records: list[dict], snapshot: dict | None = None,
                     title: str = "Community LLM evidence dashboard", human_grades: list[dict] | None = None) -> str:
    template = resources.files("community_llm_evals").joinpath("dashboard_template.html").read_text(encoding="utf-8")
    data = build_data(meta, records, snapshot, human_grades)
    banner = ""
    if data["meta"]["mock"]:
        banner = (f'<div class="banner" role="note"><strong>{html.escape(MOCK_BANNER)}</strong>'
                  "<span>The numbers on this page show what the dashboard looks like. They are not results about any real "
                  "model.</span></div>")
    elif draft_real_run(meta):
        banner = (f'<div class="banner" role="note"><strong>{html.escape(DRAFT_REAL_BANNER)}</strong>'
                  f"<span>{meta.get('n_unreviewed')} of {meta.get('n_cases')} test cases are drafts. Treat these results as "
                  "provisional until a native speaker has reviewed every case.</span></div>")
    return (template.replace(TOKEN_TITLE, html.escape(title)).replace(TOKEN_BANNER, banner)
            .replace(TOKEN_DATA, _json_for_script(data)))
