from e2e_fixture.sample import parse_config


def test_parse_config_reads_key_value_pairs():
    result = parse_config("a=1\nb=2\n")
    assert result == {"a": "1", "b": "2"}


def test_parse_config_ignores_lines_without_equals():
    result = parse_config("a=1\nnot a kv line\nb=2\n")
    assert result == {"a": "1", "b": "2"}
