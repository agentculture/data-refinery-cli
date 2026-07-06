"""Tests for ``data-refinery refine lineage`` — the lineage.json read-back verb."""

from __future__ import annotations

import json

import pytest

from data_refinery.cli import main
from data_refinery.refine import dataset


def _write_jsonl(path, lines: list[dict]) -> None:
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")


def _line(task_id: str, rating, **overrides) -> dict:
    base = {
        "task_id": task_id,
        "request": f"request {task_id}",
        "summary": f"summary {task_id}",
        "rating": rating,
        "notes": "",
        "status": "ok",
        "at": "2026-07-01T00:00:00+00:00",
        "stats": {"steps": 1, "files_changed": 1, "bytes_written": 10},
    }
    base.update(overrides)
    return base


@pytest.fixture
def built_dataset(tmp_path):
    graded = tmp_path / "graded.jsonl"
    _write_jsonl(
        graded,
        [_line("t1", 5), _line("t2", 4), _line("t3", 3), _line("t4", 2), _line("t5", 1)],
    )
    out = tmp_path / "out"
    dataset.run_refine_dataset(graded, min_rating=4, split="50/50", seed=3, out_dir=out)
    return out


# --- round trip -------------------------------------------------------------


def test_lineage_round_trip_via_library(built_dataset) -> None:
    lineage = dataset.read_lineage(built_dataset)
    on_disk = json.loads((built_dataset / "lineage.json").read_text())
    assert lineage == on_disk
    assert lineage["aggregate"]["kept_count"] == 2  # ratings 5 and 4 only


def test_lineage_round_trip_via_cli_json(built_dataset, capsys) -> None:
    rc = main(["refine", "lineage", "--dataset", str(built_dataset), "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["aggregate"]["min_rating"] == 4
    assert payload["aggregate"]["split"] == "50/50"
    assert payload["aggregate"]["seed"] == 3
    assert {ex["task_id"] for ex in payload["examples"]} == {"t1", "t2"}


def test_lineage_grade_distribution_over_all_valid_lines(built_dataset) -> None:
    lineage = dataset.read_lineage(built_dataset)
    # 5 valid lines rated 5,4,3,2,1 -> one each, regardless of the min_rating filter
    assert lineage["aggregate"]["grade_distribution"] == {
        "1": 1,
        "2": 1,
        "3": 1,
        "4": 1,
        "5": 1,
    }


def test_lineage_text_mode_shows_grade_distribution(built_dataset, capsys) -> None:
    rc = main(["refine", "lineage", "--dataset", str(built_dataset)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "grade distribution:" in out
    assert "train_sha256:" in out
    assert "eval_sha256:" in out


# --- integrity: the lineage hashes match the emitted files ----------------


def test_lineage_file_hashes_match_emitted_files(built_dataset) -> None:
    lineage = dataset.read_lineage(built_dataset)
    agg = lineage["aggregate"]
    from data_refinery.store.envelope import content_hash

    train_text = (built_dataset / "train.jsonl").read_text()
    eval_text = (built_dataset / "eval.jsonl").read_text()
    assert agg["train_sha256"] == content_hash(train_text)
    assert agg["eval_sha256"] == content_hash(eval_text)


# --- absent / corrupt lineage.json -----------------------------------------


def test_lineage_missing_exits_1_with_hint(tmp_path, capsys) -> None:
    rc = main(["refine", "lineage", "--dataset", str(tmp_path / "nope")])
    assert rc == 1
    err = capsys.readouterr().err
    assert err.startswith("error:")
    assert "hint:" in err


def test_lineage_missing_json_mode_exits_1(tmp_path, capsys) -> None:
    rc = main(["refine", "lineage", "--dataset", str(tmp_path / "nope"), "--json"])
    assert rc == 1
    payload = json.loads(capsys.readouterr().err)
    assert payload["code"] == 1
    assert payload["remediation"]


def test_lineage_corrupt_json_exits_2(tmp_path, capsys) -> None:
    bad_dir = tmp_path / "bad"
    bad_dir.mkdir()
    (bad_dir / "lineage.json").write_text("{not valid json", encoding="utf-8")
    rc = main(["refine", "lineage", "--dataset", str(bad_dir)])
    assert rc == 2
    assert "hint:" in capsys.readouterr().err


# --- main()-level wiring ----------------------------------------------------


def test_lineage_verb_registered_end_to_end(built_dataset) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["refine", "lineage", "--help"])
    assert exc.value.code == 0
