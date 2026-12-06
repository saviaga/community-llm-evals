import yaml

from community_llm_evals.cli import main


def test_validate_ok(root, monkeypatch, capsys):
    monkeypatch.chdir(root)
    assert main(["validate"]) == 0
    assert "5 test cases" in capsys.readouterr().out


def test_cli_export_run_report(root, tmp_path, monkeypatch):
    monkeypatch.chdir(root)
    out = tmp_path / "pf.yaml"
    assert main(["export", "promptfoo", "--models", "openai:m", "--judges", "anthropic:j1", "openai:j2", "-o", str(out)]) == 0
    assert len(yaml.safe_load(out.read_text(encoding="utf-8"))["tests"]) == 10
    assert main(["run", "--models", "mock:model-c", "--judges", "mock:judge-a", "mock:judge-b", "--out", str(tmp_path / "runs"), "--quiet"]) == 0
    run_dir = next((tmp_path / "runs").iterdir())
    assert main(["report", str(run_dir)]) == 0
    assert (run_dir / "report.md").exists() and (run_dir / "report.html").exists()
    assert (run_dir / "snapshot.json").exists()
