"""Surviving pure census helpers; retired host-table and tag-scrape fixtures are gone."""
import json

import pytest

import oc_archive as archive


@pytest.mark.parametrize('kind', ['missing', 'malformed'])
def test_json_read_errors_keep_their_named_status(tmp_path, kind):
    path = tmp_path / 'source.json'
    if kind == 'malformed':
        path.write_text('{')
    with pytest.raises(archive.SourceError) as error:
        archive.read_json(path)
    assert error.value.status == kind


def test_json_read_keeps_the_exact_object(tmp_path):
    path = tmp_path / 'source.json'
    value = {'bytes': 123, 'label': 'Native source'}
    path.write_text(json.dumps(value))
    assert archive.read_json(path) == value


def test_native_file_walk_reports_real_bytes_without_following_symlinks(tmp_path):
    root = tmp_path / 'measured'
    root.mkdir()
    (root / 'one').write_bytes(b'123')
    (root / 'nested').mkdir()
    (root / 'nested/two').write_bytes(b'4567')
    outside = tmp_path / 'outside'
    outside.write_bytes(b'not part of the selected tree')
    (root / 'link').symlink_to(outside)
    result = archive.walk_files([root])
    assert result['status'] == 'ok' and result['bytes'] == 7 and result['files'] == 2
    missing = archive.walk_files([tmp_path / 'absent'])
    assert missing['status'] == 'missing' and missing['bytes'] is None


def test_selected_paths_uses_the_explicit_selection_and_reports_read_errors(tmp_path):
    (tmp_path / 'one.json').write_text('{}')
    (tmp_path / 'two.txt').write_text('text')
    assert archive.selected_paths(tmp_path, lambda name: name.endswith('.json')) == [
        tmp_path / 'one.json']
    assert archive.selected_paths(tmp_path / 'absent', lambda name: True) == []
