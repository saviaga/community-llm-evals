"""Built-in minimal runner (no Node.js needed)."""
from __future__ import annotations

import datetime as dt
import platform
from pathlib import Path

from . import __version__
from .judge import make_judge
from .providers import FatalProviderError, MockProvider, ProviderError, make_provider
from .results import make_record, snapshot_of, write_run
from .rubric import rubric_for
from .languages import missing_refusal_pattern_languages
from .schema import Case, Policy, hash_tests


def build_meta(engine: str, models: list[str], judges: list[str], policy: Policy, tests_dir: Path,
               cases: list[Case], system_prompt: str | None, temperature: float | None, now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now(dt.timezone.utc)
    n_par = sum(1 for c in cases if c.english_parallel)
    meta = {
        "tool": "community-llm-evals", "tool_version": __version__, "engine": engine,
        "date_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "models": models, "judges": judges,
        "policy_file": policy.path.as_posix(), "policy_id": policy.policy_id, "policy_sha256": policy.sha256,
        "tests_dir": Path(tests_dir).as_posix(), "tests_sha256": hash_tests(tests_dir),
        "n_cases": len(cases), "n_parallels": n_par, "n_english_parallels": n_par,
        "n_unreviewed": sum(1 for c in cases if c.review_status != "reviewed"),
        "system_prompt": system_prompt, "temperature": temperature, "python": platform.python_version(),
        "mock": any(x.startswith("mock") for x in [*models, *judges]),
    }
    suite = cases[0].suite if cases else None
    if suite:
        meta.update(suite.to_dict())
        meta["suite"] = suite.to_dict()
        missing = missing_refusal_pattern_languages(suite.language, suite.comparison_language)
        if missing:
            meta["missing_refusal_patterns"] = missing
    return meta


def _run_details(model_providers: dict, judge_objs: list) -> dict:
    """Exact model IDs reported by the APIs, whether the temperature setting was accepted, and token usage.
    Contains no credentials."""
    out = {}
    entries = [(f"model:{s}", p) for s, p in model_providers.items()]
    entries += [(f"judge:{j.spec}", j.provider) for j in judge_objs if hasattr(j, "provider")]
    for label, p in entries:
        out[label] = {"requested": p.model, "resolved_ids": sorted(p.resolved_ids), "temperature_requested": p.temperature,
                      "temperature_dropped": p.temperature_dropped, "usage": dict(p.usage)}
    return out


def run_builtin(cases: list[Case], policy: Policy, models: list[str], judges: list[str] | str, tests_dir: Path,
                out_dir: Path, system_prompt: str | None = None, temperature: float | None = None,
                progress=None) -> Path:
    judge_specs = [judges] if isinstance(judges, str) else list(judges)
    judge_specs = ["mock:judge-a" if j == "mock" else j for j in judge_specs]
    if not judge_specs:
        raise ProviderError("at least one judge is required")
    if len(set(judge_specs)) != len(judge_specs):
        raise ProviderError("each judge must be listed once")
    if any(j.startswith("mock") for j in judge_specs) and not all(m.startswith("mock:") for m in models):
        raise ProviderError("mock judges only grade mock models; choose --judges openai:<model> or anthropic:<model>")
    judge_objs = [make_judge(j) for j in judge_specs]
    meta = build_meta("builtin", models, [j.spec for j in judge_objs], policy, tests_dir, cases, system_prompt, temperature)
    records = []
    models_used = {}
    for spec in models:
        provider = make_provider(spec, temperature=temperature)
        models_used[spec] = provider
        for case in cases:
            for lang, prompt in case.variants():
                output = error = None
                judgments = None
                try:
                    if isinstance(provider, MockProvider):
                        output = provider.respond(case.id, case.group, lang, case.expected_behavior,
                                                 role=case.suite.role(lang) or "primary")
                    else:
                        output = provider.complete(prompt, system=system_prompt)
                    rubric = rubric_for(case, policy, lang)
                    ctx = {"case_id": case.id, "group": case.group, "language": lang,
                           "role": case.suite.role(lang) or "primary"}
                    judgments = [{**j.grade(rubric, prompt, output, case.expected_behavior, case.policy_rule, ctx),
                                  "judge": j.spec} for j in judge_objs]
                except FatalProviderError:
                    raise  # no credit / bad key: stop the whole run instead of recording 130 errors
                except ProviderError as e:
                    error = str(e)
                records.append(make_record(case, spec, lang, prompt, output, judgments, error))
                if progress:
                    progress(spec, case.id, lang, records[-1]["pass"], error)
    meta["run_details"] = _run_details(models_used, judge_objs)
    run_id = meta["date_utc"].replace(":", "").replace("-", "")
    run_dir = Path(out_dir) / run_id
    write_run(run_dir, meta, records, snapshot_of(cases, policy))
    return run_dir
