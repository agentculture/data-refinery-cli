"""Tests for ``data-refinery refine dataset`` (library + CLI).

Sloth's chat-schema rules (`sloth.tune.datasets._validate_chat_record` /
`_validate_chat_message` in the sibling unsloth-cli repo) are asserted here
structurally rather than imported — a test in *this* repo must not depend on a
sibling checkout being present on the test machine / in CI. The rules asserted
below (record has exactly the key ``"messages"``, a non-empty list, each
message exactly ``{"role", "content"}`` with role in
``{"system","user","assistant"}`` and string content) were verified by hand
against the real `validate_dataset` against this module's actual output.
"""

from __future__ import annotations

import json

import pytest

from data_refinery.cli import main
from data_refinery.refine import dataset

_VALID_ROLES = {"system", "user", "assistant"}


def _assert_sloth_chat_record(record: dict) -> None:
    """Structurally mirror sloth's chat-schema validation (see module docstring)."""
    assert set(record.keys()) == {"messages"}
    messages = record["messages"]
    assert isinstance(messages, list) and messages
    for msg in messages:
        assert set(msg.keys()) == {"role", "content"}
        assert msg["role"] in _VALID_ROLES
        assert isinstance(msg["content"], str)


def _write_jsonl(path, lines: list[dict]) -> None:
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")


def _line(task_id: str, rating, *, status: str = "ok", **overrides) -> dict:
    base = {
        "task_id": task_id,
        "request": f"request for {task_id}",
        "summary": f"summary for {task_id}",
        "rating": rating,
        "notes": "",
        "status": status,
        "at": "2026-07-01T00:00:00+00:00",
        "stats": {"steps": 1, "files_changed": 1, "bytes_written": 10},
    }
    base.update(overrides)
    return base


# --- pure library: validate_export_line ---------------------------------


def test_validate_export_line_accepts_null_rating() -> None:
    result = dataset.validate_export_line(_line("t1", None))
    assert result["valid"] is True


def test_validate_export_line_rejects_out_of_range_rating() -> None:
    result = dataset.validate_export_line(_line("t1", 6))
    assert result["valid"] is False
    assert any("rating" in e for e in result["errors"])


def test_validate_export_line_rejects_bool_rating() -> None:
    result = dataset.validate_export_line(_line("t1", True))
    assert result["valid"] is False


def test_validate_export_line_requires_task_id() -> None:
    bad = _line("t1", 5)
    bad["task_id"] = ""
    result = dataset.validate_export_line(bad)
    assert result["valid"] is False
    assert any("task_id" in e for e in result["errors"])


def test_validate_export_line_rejects_non_object() -> None:
    assert dataset.validate_export_line([1, 2, 3])["valid"] is False


def test_validate_export_line_tolerates_missing_stats_and_notes() -> None:
    line = _line("t1", 5)
    del line["stats"]
    del line["notes"]
    assert dataset.validate_export_line(line)["valid"] is True


def test_validate_export_line_rejects_bad_stats_type() -> None:
    line = _line("t1", 5, stats={"steps": "six"})
    result = dataset.validate_export_line(line)
    assert result["valid"] is False
    assert any("stats.steps" in e for e in result["errors"])


# --- the 3-line fixture (ratings 5,4,2; threshold 4) ---------------------


@pytest.fixture
def three_line_fixture(tmp_path):
    path = tmp_path / "graded.jsonl"
    _write_jsonl(
        path,
        [
            _line("t1", 5, at="2026-07-01T00:00:00+00:00"),
            _line("t2", 4, at="2026-07-02T00:00:00+00:00"),
            _line("t3", 2, at="2026-07-03T00:00:00+00:00"),
        ],
    )
    return path


def test_three_line_fixture_keeps_exactly_two_above_threshold(three_line_fixture, tmp_path) -> None:
    out = tmp_path / "out"
    result = dataset.run_refine_dataset(three_line_fixture, min_rating=4, out_dir=out)
    agg = result["payload"]["aggregate"]
    assert agg["input_count"] == 3
    assert agg["malformed_count"] == 0
    assert agg["kept_count"] == 2
    assert agg["filtered_count"] == 1

    lineage = json.loads((out / "lineage.json").read_text())
    task_ids = {ex["task_id"] for ex in lineage["examples"]}
    assert task_ids == {"t1", "t2"}
    assert "t3" not in task_ids  # rating-2 line is absent


def test_three_line_fixture_provenance_shape(three_line_fixture, tmp_path) -> None:
    out = tmp_path / "out"
    dataset.run_refine_dataset(three_line_fixture, min_rating=4, out_dir=out)
    lineage = json.loads((out / "lineage.json").read_text())
    for ex in lineage["examples"]:
        assert set(ex.keys()) == {"source", "task_id", "rating", "content_sha256", "exported_at"}
        assert ex["source"] == "colleague"
        assert ex["rating"] >= 4


def test_three_line_fixture_examples_pass_sloth_chat_schema(three_line_fixture, tmp_path) -> None:
    out = tmp_path / "out"
    dataset.run_refine_dataset(three_line_fixture, min_rating=4, seed=1, split="50/50", out_dir=out)
    for name in ("train.jsonl", "eval.jsonl"):
        text = (out / name).read_text()
        for raw_line in text.splitlines():
            if raw_line.strip():
                _assert_sloth_chat_record(json.loads(raw_line))


def test_three_line_fixture_cli_json_mode(three_line_fixture, tmp_path, capsys) -> None:
    out = tmp_path / "out"
    rc = main(
        [
            "refine",
            "dataset",
            "--from",
            str(three_line_fixture),
            "--min-rating",
            "4",
            "--out",
            str(out),
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["aggregate"]["kept_count"] == 2


# --- malformed lines are skipped, never silently dropped -----------------


def test_malformed_line_skipped_with_diagnostic_and_count(tmp_path, capsys) -> None:
    path = tmp_path / "graded.jsonl"
    path.write_text(
        json.dumps(_line("t1", 5)) + "\n"
        "not json at all\n"
        + json.dumps({"task_id": "t2"})
        + "\n"  # missing required keys
        + json.dumps(_line("t3", 4))
        + "\n",
        encoding="utf-8",
    )
    out = tmp_path / "out"
    rc = main(["refine", "dataset", "--from", str(path), "--min-rating", "4", "--out", str(out)])
    assert rc == 0
    err = capsys.readouterr().err
    assert err.count("refine: skipping malformed line") == 2
    assert "line 2" in err
    assert "line 3" in err

    lineage = json.loads((out / "lineage.json").read_text())
    assert lineage["aggregate"]["malformed_count"] == 2
    assert lineage["aggregate"]["input_count"] == 4  # 2 valid + 2 malformed


# --- filter: status + ungraded (null rating) ------------------------------


def test_non_ok_status_is_filtered(tmp_path) -> None:
    path = tmp_path / "graded.jsonl"
    _write_jsonl(path, [_line("t1", 5, status="error"), _line("t2", 5, status="ok")])
    out = tmp_path / "out"
    result = dataset.run_refine_dataset(path, min_rating=4, out_dir=out)
    agg = result["payload"]["aggregate"]
    assert agg["kept_count"] == 1
    assert agg["filtered_count"] == 1


def test_ungraded_null_rating_is_filtered_not_malformed(tmp_path) -> None:
    path = tmp_path / "graded.jsonl"
    _write_jsonl(path, [_line("t1", None), _line("t2", 5)])
    out = tmp_path / "out"
    result = dataset.run_refine_dataset(path, min_rating=4, out_dir=out)
    agg = result["payload"]["aggregate"]
    assert agg["malformed_count"] == 0  # a null rating is valid shape, just ungraded
    assert agg["filtered_count"] == 1
    assert agg["kept_count"] == 1


# --- dedup by content hash -------------------------------------------------


def test_dedup_collapses_identical_content(tmp_path) -> None:
    path = tmp_path / "graded.jsonl"
    _write_jsonl(
        path,
        [
            _line("t1", 5, request="same request", summary="same summary"),
            _line("t2", 5, request="same request", summary="same summary"),
            _line("t3", 5, request="different request", summary="different summary"),
        ],
    )
    out = tmp_path / "out"
    result = dataset.run_refine_dataset(path, min_rating=4, out_dir=out)
    agg = result["payload"]["aggregate"]
    assert agg["duplicates_removed"] == 1
    assert agg["kept_count"] == 2

    lineage = json.loads((out / "lineage.json").read_text())
    assert {ex["task_id"] for ex in lineage["examples"]} == {"t1", "t3"}  # first id kept


# --- disjoint split property (20-line fixture) ----------------------------


@pytest.fixture
def twenty_line_fixture(tmp_path):
    path = tmp_path / "graded.jsonl"
    lines = [_line(f"t{i}", 5, request=f"req {i}", summary=f"sum {i}") for i in range(20)]
    _write_jsonl(path, lines)
    return path


def test_disjoint_split_no_shared_content_hash(twenty_line_fixture, tmp_path) -> None:
    out = tmp_path / "out"
    dataset.run_refine_dataset(
        twenty_line_fixture, min_rating=4, split="70/30", seed=7, out_dir=out
    )
    lineage = json.loads((out / "lineage.json").read_text())
    agg = lineage["aggregate"]
    assert agg["train_size"] + agg["eval_size"] == agg["kept_count"] == 20
    assert agg["train_size"] > 0 and agg["eval_size"] > 0

    train_requests = {
        json.loads(line)["messages"][0]["content"]
        for line in (out / "train.jsonl").read_text().splitlines()
        if line.strip()
    }
    eval_requests = {
        json.loads(line)["messages"][0]["content"]
        for line in (out / "eval.jsonl").read_text().splitlines()
        if line.strip()
    }
    assert train_requests.isdisjoint(eval_requests)

    # also check by the lineage-recorded content_sha256 directly
    all_shas = [ex["content_sha256"] for ex in lineage["examples"]]
    assert len(all_shas) == len(set(all_shas))  # no duplicate hash slipped through


def test_disjoint_split_ratio_produces_expected_sizes(twenty_line_fixture, tmp_path) -> None:
    out = tmp_path / "out"
    dataset.run_refine_dataset(
        twenty_line_fixture, min_rating=4, split="80/20", seed=0, out_dir=out
    )
    lineage = json.loads((out / "lineage.json").read_text())
    agg = lineage["aggregate"]
    assert agg["train_size"] == 16
    assert agg["eval_size"] == 4


# --- deterministic given the same seed ------------------------------------


def test_deterministic_given_same_seed(twenty_line_fixture, tmp_path) -> None:
    out_a = tmp_path / "out_a"
    out_b = tmp_path / "out_b"
    dataset.run_refine_dataset(twenty_line_fixture, min_rating=4, seed=42, out_dir=out_a)
    dataset.run_refine_dataset(twenty_line_fixture, min_rating=4, seed=42, out_dir=out_b)
    assert (out_a / "train.jsonl").read_text() == (out_b / "train.jsonl").read_text()
    assert (out_a / "eval.jsonl").read_text() == (out_b / "eval.jsonl").read_text()


def test_different_seed_can_change_split_order(twenty_line_fixture, tmp_path) -> None:
    out_a = tmp_path / "out_a"
    out_b = tmp_path / "out_b"
    dataset.run_refine_dataset(twenty_line_fixture, min_rating=4, seed=0, out_dir=out_a)
    dataset.run_refine_dataset(twenty_line_fixture, min_rating=4, seed=1, out_dir=out_b)
    # both runs are internally disjoint and deterministic; they need not match
    # each other, but each must reproduce itself (covered above).
    assert (out_a / "train.jsonl").exists() and (out_b / "train.jsonl").exists()


# --- --split parsing --------------------------------------------------------


def test_parse_split_ratio_rejects_bad_format() -> None:
    from data_refinery.cli._errors import CliError

    with pytest.raises(CliError):
        dataset.parse_split_ratio("90-10")


def test_parse_split_ratio_rejects_both_zero() -> None:
    from data_refinery.cli._errors import CliError

    with pytest.raises(CliError):
        dataset.parse_split_ratio("0/0")


def test_parse_split_ratio_ok() -> None:
    assert dataset.parse_split_ratio("90/10") == (90, 10)


# --- schema flag -------------------------------------------------------------


def test_unknown_schema_raises_clean_error(three_line_fixture, tmp_path) -> None:
    from data_refinery.cli._errors import CliError

    with pytest.raises(CliError):
        dataset.run_refine_dataset(
            three_line_fixture, schema="task", min_rating=4, out_dir=tmp_path / "out"
        )


def test_missing_from_file_cli_exits_1(tmp_path, capsys) -> None:
    rc = main(
        [
            "refine",
            "dataset",
            "--from",
            str(tmp_path / "does-not-exist.jsonl"),
            "--out",
            str(tmp_path / "out"),
        ]
    )
    assert rc == 1
    assert "hint:" in capsys.readouterr().err


def test_non_utf8_export_raises_env_error(tmp_path) -> None:
    """A non-UTF-8 ``--from`` file is a structured env error, not "unexpected".

    ``UnicodeDecodeError`` is a ``ValueError``, not an ``OSError`` — before the
    fix it slipped past ``parse_export_jsonl``'s ``except OSError`` and reached
    the dispatcher's catch-all (exit 1, "unexpected"). It is now caught and
    re-raised as ``EXIT_ENV_ERROR`` (exit 2) with a UTF-8 remediation.
    """
    from data_refinery.cli._errors import EXIT_ENV_ERROR, CliError

    bad = tmp_path / "latin1.jsonl"
    bad.write_bytes(b'{"task_id": "caf\xe9 not utf-8"}\n')  # lone 0xE9, invalid UTF-8
    with pytest.raises(CliError) as exc_info:
        dataset.parse_export_jsonl(bad)
    assert exc_info.value.code == EXIT_ENV_ERROR
    assert "UTF-8" in exc_info.value.message


def test_non_utf8_lineage_raises_env_error(tmp_path) -> None:
    """A corrupt (non-UTF-8) ``lineage.json`` is a structured env error too.

    Mirrors :func:`test_non_utf8_export_raises_env_error` for the read-back path
    (``read_lineage``), the second site that caught only ``OSError``.
    """
    from data_refinery.cli._errors import EXIT_ENV_ERROR, CliError

    (tmp_path / "lineage.json").write_bytes(b'{"aggregate": "\xff\xfe"}\n')
    with pytest.raises(CliError) as exc_info:
        dataset.read_lineage(tmp_path)
    assert exc_info.value.code == EXIT_ENV_ERROR
    assert "UTF-8" in exc_info.value.message


# --- main()-level wiring: verbs are actually registered -------------------


def test_refine_help_wiring(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["refine", "--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "dataset" in out and "lineage" in out


def test_refine_dataset_help_wiring(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["refine", "dataset", "--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "--from" in out and "--out" in out and "--split" in out


def test_refine_lineage_help_wiring(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["refine", "lineage", "--help"])
    assert exc.value.code == 0
    assert "--dataset" in capsys.readouterr().out


def test_refine_bare_noun_prints_overview(capsys) -> None:
    rc = main(["refine"])
    assert rc == 0
    assert capsys.readouterr().out.strip()


def test_refine_overview_json_shape(capsys) -> None:
    rc = main(["refine", "overview", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["subject"] == "data-refinery refine"
    assert isinstance(payload["sections"], list) and payload["sections"]


def test_explain_refine_entry_exists(capsys) -> None:
    rc = main(["explain", "refine"])
    assert rc == 0
    assert "refine" in capsys.readouterr().out.lower()
