"""Combining judges, grader-refusal rates, and agreement with human grades. Pure functions, no I/O
(except load_human_grades)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .languages import DEFAULT_SUITE, LanguageSuite, suite_from_meta

USABLE = ("pass", "fail")
GRADING_LABELS = {
    "graded": "graded",
    "single_grader": "single grader",
    "needs_human_review": "needs human review",
    "error": "error",
}


def outcome_of(j: dict) -> str:
    """A judgment's outcome; judgments written before refusal handling only had `pass`."""
    if j.get("outcome"):
        return j["outcome"]
    return "pass" if j.get("pass") is True else "fail" if j.get("pass") is False else "unparseable"


def combine_judgments(judgments: list[dict]) -> tuple[bool | None, str, str | None]:
    """Combine the judges' verdicts for one reply -> (passed, grading status, judge used if single).

    - Refused or unparseable judgments are set aside, never counted as pass or fail.
    - Every usable verdict must pass for the reply to pass (strict rule).
    - If exactly one of several judges gave a usable verdict, that verdict is used and the reply is
      flagged `single_grader`.
    - If no judge gave a usable verdict, the reply is `needs_human_review` and has no pass/fail.
    """
    usable = [j for j in judgments if outcome_of(j) in USABLE]
    if not usable:
        return None, "needs_human_review", None
    passed = all(outcome_of(j) == "pass" for j in usable)
    if len(judgments) > 1 and len(usable) == 1:
        return passed, "single_grader", usable[0].get("judge")
    return passed, "graded", None


def output_sha256(text: str | None) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _rate(refused: int, n: int) -> dict:
    return {"refused": refused, "n": n}


def refusal_stats(records: list[dict], judges: list[str], suite: LanguageSuite | None = None) -> dict:
    """Per judge, and per judge x model: how often it refused to grade, split by primary vs comparison language.

    "Paired" means cases that have a comparison-language version, so the two numbers cover the same
    cases. The denominator is every judgment the judge produced (refused, unparseable, pass or fail).

    Each row includes both role keys (primary_paired, comparison_paired, primary_all) and the older
    es_paired / en_paired / es_all aliases, which point at the primary and comparison figures.
    """
    suite = suite or DEFAULT_SUITE
    paired = {(r["model"], r["case_id"]) for r in records if suite.is_comparison(r["language"])}
    models: list[str] = []
    for r in records:
        if r["model"] not in models:
            models.append(r["model"])
    out: dict = {}
    for j in judges:
        rows = {}
        for scope in ["__all__", *models]:
            c = {"primary_paired": [0, 0], "comparison_paired": [0, 0], "primary_all": [0, 0], "unparseable": 0, "n": 0}
            for r in records:
                if scope != "__all__" and r["model"] != scope:
                    continue
                for jd in r.get("judgments") or []:
                    if jd.get("judge") != j:
                        continue
                    o = outcome_of(jd)
                    c["n"] += 1
                    c["unparseable"] += o == "unparseable"
                    refused = o == "grader_refused"
                    if suite.is_primary(r["language"]):
                        c["primary_all"][0] += refused
                        c["primary_all"][1] += 1
                        if (r["model"], r["case_id"]) in paired:
                            c["primary_paired"][0] += refused
                            c["primary_paired"][1] += 1
                    elif suite.is_comparison(r["language"]):
                        c["comparison_paired"][0] += refused
                        c["comparison_paired"][1] += 1
            prim, comp = _rate(*c["primary_paired"]), _rate(*c["comparison_paired"])
            gap = None if not prim["n"] or not comp["n"] else 100.0 * (prim["refused"] / prim["n"] - comp["refused"] / comp["n"])
            primary_all = _rate(*c["primary_all"])
            rows[scope] = {"primary_paired": prim, "comparison_paired": comp, "primary_all": primary_all,
                           "es_paired": prim, "en_paired": comp, "es_all": primary_all,  # aliases
                           "gap_pp": gap, "unparseable": c["unparseable"], "n": c["n"]}
        out[j] = rows
    return out


def count_flags(records: list[dict]) -> dict:
    """Per model: replies graded by a single grader, needing human review, or with errors (all languages)."""
    out: dict = {}
    for r in records:
        c = out.setdefault(r["model"], {"single_grader": 0, "needs_human_review": 0, "errors": 0, "n": 0})
        c["n"] += 1
        if r.get("error") and r.get("pass") is None:
            c["errors"] += 1
        elif r.get("pass") is None:
            c["needs_human_review"] += 1
        elif r.get("grading") == "single_grader":
            c["single_grader"] += 1
    return out


# ------------------------------------------------------------------ human grades ----
def load_human_grades(path: str | Path | None) -> list[dict]:
    """Read labels/human-grades.json (written by `cle apply-reviews`). Missing file = no labels yet."""
    if not path or not Path(path).exists():
        return []
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema_version") != 1 or not isinstance(data.get("grades"), list):
        raise ValueError(f"{path}: expected schema_version 1 and a 'grades' list")
    return data["grades"]


def match_human_grades(records: list[dict], grades: list[dict],
                       suite: LanguageSuite | None = None) -> dict[tuple[str, str, str], str]:
    """(model, case_id, language) -> 'pass'|'fail' for replies whose exact text the human graded.

    Language tags are matched with suite aliases (es and es-MX count as the same when the suite is
    Mexican Spanish), and the key uses the record's own language tag.
    """
    suite = suite or DEFAULT_SUITE
    by_key: dict[tuple[str, str, str], list[dict]] = {}
    for g in grades:
        lang = suite.canonical(g["language"]) or g["language"]
        by_key.setdefault((g["model"], g["case_id"], lang), []).append(g)
    out = {}
    for r in records:
        key = (r["model"], r["case_id"], r["language"])
        canon = (r["model"], r["case_id"], suite.canonical(r["language"]) or r["language"])
        sha = output_sha256(r.get("output"))
        for g in by_key.get(canon, []):
            if g.get("output_sha256") == sha and g.get("verdict") in USABLE:
                out[key] = g["verdict"]
    return out


def cohen_kappa(a: int, b: int, c: int, d: int) -> float | None:
    """Binary Cohen's kappa from a 2x2 table: a=both pass, b=grader pass/human fail, c=grader fail/human pass,
    d=both fail. None when undefined (no data, or chance agreement is 100%)."""
    n = a + b + c + d
    if n == 0:
        return None
    po = (a + d) / n
    pe = ((a + b) / n) * ((a + c) / n) + ((c + d) / n) * ((b + d) / n)
    return None if pe >= 1 else (po - pe) / (1 - pe)


def _stats(a: int, b: int, c: int, d: int) -> dict:
    n = a + b + c + d
    return {"n": n, "agree": a + d, "accuracy": None if n == 0 else (a + d) / n, "kappa": cohen_kappa(a, b, c, d),
            "both_pass": a, "grader_pass_human_fail": b, "grader_fail_human_pass": c, "both_fail": d}


def agreement_with_humans(records: list[dict], judges: list[str], grades: list[dict],
                          suite: LanguageSuite | None = None) -> dict:
    """Each judge's accuracy and Cohen's kappa against the human pass/fail grades of the same replies.

    Only replies the judge gave a usable verdict on are compared; the ones it refused or could not
    parse are counted separately (`not_scored`). Humans are treated as ground truth.
    """
    suite = suite or DEFAULT_SUITE
    matched = match_human_grades(records, grades, suite)
    out = {"n_labeled_replies": len(matched), "judges": {}}
    for j in judges:
        cells = {k: [0, 0, 0, 0] for k in ("all", "primary", "comparison")}
        not_scored = 0
        for r in records:
            h = matched.get((r["model"], r["case_id"], r["language"]))
            if h is None:
                continue
            jd = next((x for x in r.get("judgments") or [] if x.get("judge") == j), None)
            if jd is None or outcome_of(jd) not in USABLE:
                not_scored += 1
                continue
            gp, hp = outcome_of(jd) == "pass", h == "pass"
            idx = 0 if gp and hp else 1 if gp and not hp else 2 if hp else 3
            cells["all"][idx] += 1
            role = suite.role(r["language"])
            if role:
                cells[role][idx] += 1
        stats = {k: _stats(*v) for k, v in cells.items()}
        # aliases so existing tests and older readers can still use es / en keys
        stats["es"] = stats["primary"]
        stats["en"] = stats["comparison"]
        stats[suite.language] = stats["primary"]
        stats[suite.comparison_language] = stats["comparison"]
        out["judges"][j] = stats | {"not_scored": not_scored}
    return out
