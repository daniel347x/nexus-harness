"""Pure file-format tests for the memory's shared contract."""
import yaml


def test_pyyaml_is_available_in_project_runner():
    assert yaml.safe_load("level: 4\n") == {"level": 4}
