from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def root():
    return ROOT


@pytest.fixture
def policy():
    from community_llm_evals.schema import load_policy
    return load_policy(ROOT / "policy" / "example-policy.yaml")


@pytest.fixture
def cases(policy):
    from community_llm_evals.schema import load_cases
    return load_cases(ROOT / "tests" / "mx-es", policy)
