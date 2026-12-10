import copy
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src import db_pipeline, db_verifier, main as cli
from src.input_validator import InputBatch
from src.source_selection import select_balanced_asset_batches


def make_batch(asset, sources, name="cloud.json"):
    records = tuple({"ID": f"{asset}-{source}-{i}", "asset_type": asset, "source_name": source}
                    for source, count in sources.items() for i in range(count))
    return InputBatch(Path(name), records, {asset: len(records)}, source_available=False)


def selected_counts(batches):
    return Counter((record["asset_type"], record.get("source_name"))
                   for batch in batches for record in batch.records)


def test_fifty_per_asset_with_independent_house_quotas_across_files():
    batches = [make_batch("Artwork", {house: 20 for house in ["Bonhams", "B", "C", "D", "E"]}),
               make_batch("Artwork", {"Bonhams": 20}, "more.json"),
               make_batch("Watch", {"Bonhams": 40, "B": 40})]
    before = copy.deepcopy(batches)
    selected = select_balanced_asset_batches(batches)
    assert selected_counts(selected) == Counter({("Artwork", house): 10 for house in ["Bonhams", "B", "C", "D", "E"]}
                                              | {("Watch", "Bonhams"): 25, ("Watch", "B"): 25})
    assert batches == before
    assert selected[0].source_record_indices == tuple(i for start in range(1, 101, 20) for i in range(start, start + 10))
    assert selected[0].source_available is False


def test_remainders_shortages_and_missing_house_are_reported(capsys):
    selected = select_balanced_asset_batches([
        make_batch("Artwork", {"Bonhams": 2, "B": 40, "C": 40}),
        make_batch("Watch", {None: 3, "Bonhams": 5}),
    ])
    assert selected_counts(selected) == {("Artwork", "Bonhams"): 2, ("Artwork", "B"): 24,
                                         ("Artwork", "C"): 24, ("Watch", None): 3, ("Watch", "Bonhams"): 5}
    output = capsys.readouterr().out
    assert "Shortfall: only 8 lots available (target 50)" in output
    assert "<missing source_name/auction_house>: 3 of 3" in output
    remainder = select_balanced_asset_batches([make_batch("Artwork", {"A": 30, "B": 30, "C": 30})])
    assert list(selected_counts(remainder).values()) == [17, 17, 16]


def test_more_houses_than_budget_and_empty_input():
    selected = select_balanced_asset_batches([make_batch("Artwork", {str(i): 2 for i in range(60)})])
    assert len(selected[0].records) == 50
    assert set(selected_counts(selected).values()) == {1}
    assert select_balanced_asset_batches([]) == []


@pytest.mark.parametrize("asset_choice,expected", [("1", ("artwork",)), ("9", ("artwork", "card", "watch", "jewelry", "jet", "memorabilia", "car", "gpu"))])
def test_menu_balanced_database_qa_skips_manual_count(monkeypatch, capsys, asset_choice, expected):
    answers = iter(["5", asset_choice])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    monkeypatch.setattr(cli.sys, "argv", ["main.py"])
    monkeypatch.setattr(cli, "load_config", lambda *_: None)
    captured = []
    monkeypatch.setattr(cli, "run_db_qa_pipeline", lambda options: captured.append(options) or 0)
    assert cli.main() == 0
    options = captured[0]
    assert options.qa_source == "google-cloud"
    assert options.mode == "verify-only"
    assert options.balanced_sample
    assert options.listing_limit is None
    assert options.asset_types == expected
    assert "5. Database QA - 50 lots per asset type (balanced by auction house)" in capsys.readouterr().out


def test_cli_balanced_sample_and_invalid_combinations(monkeypatch):
    monkeypatch.setattr(cli, "load_config", lambda *_: None)
    captured = []
    monkeypatch.setattr(cli, "run_db_qa_pipeline", lambda options: captured.append(options) or 0)
    base = ["main.py", "--qa-source", "google-cloud", "--balanced-sample"]
    monkeypatch.setattr(cli.sys, "argv", base)
    assert cli.main() == 0
    assert captured[0].balanced_sample
    for argv in (base + ["--limit", "50"], base + ["--limit-per-source", "10"],
                 ["main.py", "--qa-source", "local", "--balanced-sample"],
                 ["main.py", "--qa-source", "check-json", "--balanced-sample"]):
        monkeypatch.setattr(cli.sys, "argv", argv)
        with pytest.raises(SystemExit) as error:
            cli.main()
        assert error.value.code == 2
    with pytest.raises(ValueError, match="only supported"):
        db_pipeline.PipelineOptions("verify-only", balanced_sample=True)
    with pytest.raises(ValueError, match="combined"):
        db_pipeline.PipelineOptions("verify-only", qa_source="google-cloud", balanced_sample=True, listing_limit=50)


def test_cloud_discovery_joins_house_and_deduplicates(monkeypatch):
    tables = {name: name for name in ("AssetProcessing", "AssetListing", "SaleEvent", "AssetType", "Source")}
    monkeypatch.setattr(db_verifier, "_resolve_table_names", lambda *_: tables)
    select = Mock(return_value=([{"json_id": "a", "asset_type": "Artwork", "source_name": "Bonhams"}] * 2, None))
    monkeypatch.setattr(db_verifier, "_run_select", select)
    assert db_verifier.discover_cloud_records(None, ("artwork",), include_source=True) == [
        {"ID": "a", "asset_type": "Artwork", "source_name": "Bonhams"}]
    sql, params = select.call_args.args[1:]
    assert 'LEFT JOIN "Source" AS source ON sale."source_name_id" = source."source_name_id"' in sql
    assert 'source."source_name"' in sql
    assert params == (["artwork"],)
    del tables["Source"]
    with pytest.raises(ValueError, match="Source"):
        db_verifier.discover_cloud_records(None, ("artwork",), include_source=True)


def test_database_pipeline_verifies_and_reports_only_balanced_sample(tmp_path, monkeypatch):
    connection = SimpleNamespace(set_session=Mock(), close=Mock())
    monkeypatch.setattr(db_pipeline, "_create_report_run_dir", lambda *_: tmp_path)
    monkeypatch.setattr(db_pipeline, "load_config", lambda *_: SimpleNamespace(dbname="test", qa_source_mode="READ_ONLY"))
    monkeypatch.setattr(db_pipeline, "connect", lambda *_: connection)
    monkeypatch.setattr(db_pipeline, "required_tables_for_asset_types", lambda *_args, **_kwargs: ())
    monkeypatch.setattr(db_pipeline, "_resolve_table_names", lambda *_: {})
    records = list(make_batch("Artwork", {"Bonhams": 80, "B": 80}).records)
    records += list(make_batch("Watch", {"Bonhams": 80, "B": 80}).records)
    discovery = Mock(return_value=records)
    monkeypatch.setattr(db_pipeline, "discover_cloud_records", discovery)
    verify = Mock(return_value=SimpleNamespace(rows=[], records_found=100, missing_records=0, queries=[]))
    report = Mock()
    monkeypatch.setattr(db_pipeline, "verify_batches", verify)
    monkeypatch.setattr(db_pipeline, "_write_verification_reports", report)
    options = db_pipeline.PipelineOptions("verify-only", qa_source="google-cloud", asset_types=("artwork", "watch"), balanced_sample=True)
    assert db_pipeline._run_google_cloud_qa(options, Mock()) == 0
    discovery.assert_called_once_with(connection, ("artwork", "watch"), include_source=True)
    batches = verify.call_args.args[1]
    assert selected_counts(batches) == {(asset, house): 25 for asset in ("Artwork", "Watch") for house in ("Bonhams", "B")}
    assert report.call_args.args[0] == batches
    assert report.call_args.kwargs["loaded_records"] == 0
    connection.set_session.assert_called_once_with(readonly=True, autocommit=False)
    connection.close.assert_called_once()
