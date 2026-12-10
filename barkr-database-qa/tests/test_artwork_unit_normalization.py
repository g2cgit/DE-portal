import io
import json
import sys
from pathlib import Path

import pytest

from src.artwork_normalization import normalize_artwork_record, prepare_artwork_dimensions

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from normalize_artwork_units import rewrite_units, clean_file


@pytest.mark.parametrize('marker', ['N/A', ' n/a ', 'nan', '', 'null', 'None'])
def test_missing_unit_without_dimensions_becomes_null(marker):
    original = {'unit': marker, 'length': None, 'width': None, 'height': None}
    normalized, dimensions, unit = prepare_artwork_dimensions(original)
    assert normalized['unit'] is unit is None
    assert all(value is None for value in dimensions.values())
    assert original['unit'] == marker


@pytest.mark.parametrize('dimension', ['length', 'width', 'height'])
@pytest.mark.parametrize('unit', [None, 'N/A', 'ft'])
def test_unit_cannot_be_discarded_when_dimensions_exist(dimension, unit):
    with pytest.raises(ValueError):
        prepare_artwork_dimensions({dimension: 0, 'unit': unit})


def test_unrecognized_unit_is_not_hidden_even_without_dimensions():
    with pytest.raises(ValueError):
        prepare_artwork_dimensions({'unit': 'Unknown'})
    assert normalize_artwork_record({'unit': 'cm'})['unit'] == 'cm'


def test_streaming_cleanup_changes_only_top_level_unit_token():
    source = '\ufeff[\r\n  {"asset_type":"Artwork","ID":"one","nested":{"unit":"N/A"},"description":"N/A", "unit" : "N/A", "height":null},\r\n {"asset_type":"Artwork","ID":"two","unit":"N/A","width":2},\r\n {"asset_type":"Watch","unit":"N/A"}\r\n]\r\n'
    output = io.StringIO()
    result = rewrite_units(io.StringIO(source), output, chunk_size=17)
    assert result['records'] == 3 and result['changed_records'] == 1
    assert output.getvalue() == source.replace('"unit" : "N/A"', '"unit" : null')


def test_write_keeps_original_backup_and_dry_run_is_read_only(tmp_path):
    path = tmp_path / 'input.json'
    original = b'[{"ID":"one","asset_type":"Artwork","unit":"N/A"}]\n'
    path.write_bytes(original)
    assert clean_file(path)['changed_records'] == 1
    assert path.read_bytes() == original
    result = clean_file(path, write=True, backup_dir=tmp_path / 'backup')
    assert Path(result['backup']).read_bytes() == original
    assert json.loads(path.read_text())[0]['unit'] is None
    assert clean_file(path, write=True)['changed_records'] == 0


def test_malformed_input_is_not_overwritten(tmp_path):
    path = tmp_path / 'bad.json'
    original = b'[{"asset_type":"Artwork","unit":"N/A"},]'
    path.write_bytes(original)
    with pytest.raises(ValueError):
        clean_file(path, write=True, backup_dir=tmp_path / 'backup')
    assert path.read_bytes() == original
