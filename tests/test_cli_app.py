"""`meydan app create`: the folder. CI also runs the app that it makes."""

from importlib.metadata import version

import pytest

from meydan import cli


def test_a_new_app_has_its_own_name_and_this_meydan(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cli.main(["app", "create", "ayse-pilates"])
    app = tmp_path / "ayse-pilates"
    project = (app / "pyproject.toml").read_text()
    assert 'name = "ayse-pilates"' in project
    assert f'"meydan[api,runtime]=={version("meydan")}"' in project
    assert (app / ".env").exists() and ".env" in (app / ".gitignore").read_text().splitlines()
    assert not (app / ".github").exists()
    assert [p.name for p in tmp_path.iterdir()] == ["ayse-pilates"]  # no draft is left


def test_a_folder_that_is_there_is_not_touched(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "pilates").mkdir()
    with pytest.raises(SystemExit, match="Nothing changed"):
        cli.main(["app", "create", "pilates"])
    assert list((tmp_path / "pilates").iterdir()) == []


@pytest.mark.parametrize("name", ["../pilates", "Pilates", "pilates stüdyosu", "-x", ""])
def test_a_name_that_cannot_be_a_folder(name, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit):
        cli.main(["app", "create", name])
    assert list(tmp_path.iterdir()) == []
