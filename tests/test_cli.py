"""CLI wiring for bim fetch --from-dir (no network)."""

import pytest
from typer.testing import CliRunner

from barcode_image_matcher.cli import _print_table, app

MAXI = (
    "NAZIV PROIZVODA;ROBNA MARKA;BARKOD PROIZVODA;JEDINICA MERE;PRODAJNA CENA;"
    "CENA PO JEDINICI MERE;SNIZENA CENA;DATUM POCETKA PROMOCIJE;DATUM KRAJA PROMOCIJE;"
    "VRSTA CENOVNIKA\nKrem Nutella 750g;;80176800;.75;899.99 rsd;1199.99 rsd/kg;;;;"
    "VAŽEĆI_CENOVNIK\n"
)


@pytest.fixture
def project(tmp_path, monkeypatch):
    folder = tmp_path / "data" / "manual" / "maxi"
    folder.mkdir(parents=True)
    (folder / "MEGA_MAXI_01_ULICA_GRAD_20261212.csv").write_text(MAXI, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_print_table_without_rows(capsys):
    _print_table([], ["retailer", "size"])
    assert "retailer" in capsys.readouterr().out


def test_from_dir_writes_sources(project):
    result = CliRunner().invoke(app, ["fetch", "--from-dir", "data/manual"])
    assert result.exit_code == 0, result.output
    assert (project / "reports" / "sources.json").exists()


@pytest.mark.parametrize("flags", [["--dry-run"], ["--limit", "1"]])
def test_from_dir_dry_run_or_limit_leaves_sources_alone(project, flags):
    result = CliRunner().invoke(app, ["fetch", "--from-dir", "data/manual", *flags])
    assert result.exit_code == 0, result.output
    assert not (project / "reports" / "sources.json").exists()


def test_from_dir_outside_the_project_is_refused(project, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    (outside / "maxi").mkdir()
    result = CliRunner().invoke(app, ["fetch", "--from-dir", str(outside)])
    assert result.exit_code == 2
    assert not (project / "reports" / "sources.json").exists()
