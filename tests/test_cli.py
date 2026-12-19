"""Command-line tests: they call cli.main() in-process on a demo data folder."""

import json
import zipfile

import pytest

from cognivault.cli import DEMO_PASSWORD, main

from .conftest import SAMPLE_CASES, SAMPLE_DOCS


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    data = tmp_path_factory.mktemp("cli") / "data"
    assert main(["demo", "--data", str(data), "--skip-eval"]) == 0
    return str(data)


def run(capsys, *argv):
    code = main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def test_demo_seeds_everything(demo, capsys):
    code, out, _ = run(capsys, "list", "--data", demo, "--json")
    docs = json.loads(out)
    assert code == 0 and len(docs) == len(
        [p for p in SAMPLE_DOCS.iterdir() if p.suffix in {".md", ".txt", ".pdf", ".docx", ".html"}]
    )
    assert all(d["status"] == "active" for d in docs)


def test_search_and_ask(demo, capsys):
    code, out, _ = run(capsys, "search", "--data", demo, "last in first out", "--json")
    assert code == 0 and json.loads(out)["results"][0]["document"] == "data-structures.md"
    code, out, _ = run(capsys, "ask", "--data", demo, "What is a stack?")
    assert code == 0 and "[E" in out
    code, out, _ = run(capsys, "ask", "--data", demo, "What is the capital of France?", "--json")
    assert json.loads(out)["status"] == "abstained"


def test_acting_as_a_viewer_hides_restricted_docs(demo, capsys):
    _, out, _ = run(capsys, "list", "--data", demo, "--as", "demo-viewer", "--json")
    assert "course-handbook-2026.md" not in {d["name"] for d in json.loads(out)}
    _, out, _ = run(capsys, "list", "--data", demo, "--as", "demo-editor", "--json")
    assert "course-handbook-2026.md" in {d["name"] for d in json.loads(out)}


def test_graph_study_jobs(demo, capsys):
    code, out, _ = run(capsys, "graph", "--data", demo, "--json", "--limit", "10")
    assert code == 0 and json.loads(out)["nodes"]
    code, out, _ = run(capsys, "study", "--data", demo, "--as", "demo-owner", "stats")
    assert code == 0
    code, out, _ = run(capsys, "jobs", "--data", demo)
    assert code == 0 and "SUCCEEDED" in out


def test_eval_with_threshold(demo, capsys, tmp_path):
    report = tmp_path / "report.md"
    code, out, _ = run(
        capsys,
        "eval",
        "--data",
        demo,
        "--cases",
        str(SAMPLE_CASES),
        "--split",
        "dev",
        "--configs",
        "lexical",
        "--no-answers",
        "--out",
        str(report),
        "--fail-under",
        "0.9",
    )
    assert code == 0 and "Recall@10" in report.read_text()
    code, *_ = run(
        capsys,
        "eval",
        "--data",
        demo,
        "--cases",
        str(SAMPLE_CASES),
        "--split",
        "dev",
        "--configs",
        "lexical",
        "--no-answers",
        "--fail-under",
        "1.01",
    )
    assert code == 1


def test_backup_export_doctor(demo, capsys, tmp_path):
    code, out, _ = run(capsys, "backup", "--data", demo, "create")
    assert code == 0
    code, out, _ = run(capsys, "backup", "--data", demo, "list")
    name = json.loads(out)[0]["name"]
    code, out, _ = run(capsys, "backup", "--data", demo, "verify", name)
    assert code == 0 and "ok" in out.lower()
    z = tmp_path / "ws.zip"
    assert run(capsys, "export", "--data", demo, str(z))[0] == 0
    assert "manifest.json" in zipfile.ZipFile(z).namelist()
    code, out, _ = run(capsys, "doctor", "--data", demo, "--json")
    assert code == 0 and json.loads(out)["status"] in {"ok", "warning"}


def test_users_and_workspaces(tmp_path, capsys, monkeypatch):
    data = str(tmp_path / "d")
    assert run(capsys, "init", "--data", data)[0] == 0
    monkeypatch.setenv("COGNIVAULT_NEW_PASSWORD", DEMO_PASSWORD)
    assert run(capsys, "user", "add", "--data", data, "alice", "--admin")[0] == 0
    assert run(capsys, "user", "add", "--data", data, "bob")[0] == 0
    assert run(capsys, "workspace", "create", "--data", data, "Notes", "--owner", "alice")[0] == 0
    assert run(capsys, "workspace", "member", "--data", data, "-w", "Notes", "bob", "viewer")[0] == 0
    code, out, _ = run(capsys, "user", "list", "--data", data)
    assert "alice" in out and "bob" in out
    code, _, err = run(capsys, "user", "add", "--data", data, "alice")
    assert code == 2 and "error" in err
    assert (
        run(capsys, "ingest", "--data", data, "-w", "Notes", "--as", "bob", str(SAMPLE_DOCS / "data-structures.md"))[0]
        == 2
    )  # viewers cannot add documents


def test_unknown_workspace_is_a_clean_error(demo, capsys):
    code, _, err = run(capsys, "list", "--data", demo, "-w", "No such workspace")
    assert code == 2 and err.startswith("error:")


def test_version(capsys):
    with pytest.raises(SystemExit):
        main(["--version"])
    assert "cognivault 1.0.0" in capsys.readouterr().out
