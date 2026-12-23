"""End-to-end tests on the real data that ships with the repository.

Everything else in the suite uses small invented fixtures. These tests run the pipeline on the
2022-23 seed and pin down what it must produce: they would catch a model change that silently
shifts the numbers, a seed file edited by hand, or a committed report that is out of date.
"""

from __future__ import annotations

import gzip
import hashlib
import importlib.util
import shutil
import subprocess
import tomllib
from pathlib import Path
from types import ModuleType

import pytest

from playlog import warehouse
from playlog.config import Settings
from playlog.report import build
from tests.conftest import one, rows
from tests.factories import land_plays, play, track

REPO = Path(__file__).resolve().parents[1]
SEED = REPO / "data" / "seed"
COMMITTED_REPORT = REPO / "reports" / "latest"

pytestmark = pytest.mark.skipif(not SEED.exists(), reason="the seed data is not in this checkout")


@pytest.fixture(scope="module")
def seeded(tmp_path_factory: pytest.TempPathFactory) -> Settings:
    """The repository's seed data and its versioned configuration, built in a scratch folder."""
    root = tmp_path_factory.mktemp("seeded")
    shutil.copytree(SEED, root / "data" / "seed")
    configured = tomllib.loads((REPO / "pyproject.toml").read_text())["tool"]["playlog"]
    settings = Settings(data_dir=root / "data", token_file=root / "token.json", **configured)
    warehouse.build(settings)
    return settings


def test_the_seed_rebuilds_into_the_known_history(seeded: Settings) -> None:
    connection = warehouse.connect(seeded.warehouse_path, read_only=True)

    (summary,) = rows(
        connection,
        "select count(*) as plays, count(distinct track_id) as tracks, min(ended_at)::date as first, max(ended_at)::date as last from fct_plays",
    )
    connection.close()

    assert summary["plays"] == 2194
    assert summary["tracks"] == 1673
    assert (str(summary["first"]), str(summary["last"])) == ("2022-12-04", "2023-03-23")


def test_the_seed_passes_every_data_quality_check(seeded: Settings) -> None:
    connection = warehouse.connect(seeded.warehouse_path, read_only=True)

    failed = [result.name for result in warehouse.run_checks(connection) if not result.passed]
    connection.close()

    assert failed == []


def test_the_rebuilt_data_accounts_for_every_row_of_the_2022_database(seeded: Settings) -> None:
    connection = warehouse.connect(seeded.warehouse_path, read_only=True)
    queries = dict(warehouse.sql_files("report"))

    (audit,) = rows(connection, queries["legacy_audit"])
    connection.close()

    assert audit == {
        "legacy_rows": 2007,
        "legacy_rows_recovered": 2007,
        # Fetched by the old loader, then thrown away together with the batch they arrived in.
        "fetched_but_never_stored": 109,
        "fetched_before_the_table_existed": 78,
        "rows_with_wrong_artist": 62,
        "wrong_artist_rows_named_various_artists": 44,
    }


def test_no_compilation_placeholder_is_counted_as_an_artist(seeded: Settings) -> None:
    connection = warehouse.connect(seeded.warehouse_path, read_only=True)

    placeholders = one(
        connection, "select count(*) from dim_tracks where artist_name = 'Various Artists'"
    )
    connection.close()

    assert placeholders == 0


def test_more_than_half_of_the_old_fetches_hit_the_limit_of_the_api(seeded: Settings) -> None:
    connection = warehouse.connect(seeded.warehouse_path, read_only=True)

    (windows,) = rows(
        connection,
        "select count(*) as fetches, count(*) filter (where is_saturated) as full_ones, "
        "count(*) filter (where items = 0) as empty_ones from fetch_windows",
    )
    connection.close()

    # 72 versions of data.json were committed: 2 held an error message, 1 only changed the
    # file's mode. Of the 69 real responses, 2 are empty and 39 came back full.
    assert windows == {"fetches": 69, "full_ones": 39, "empty_ones": 2}


def test_about_a_third_of_the_period_was_observed(seeded: Settings) -> None:
    connection = warehouse.connect(seeded.warehouse_path, read_only=True)

    hours = one(
        connection,
        "select sum(epoch(observed_until - observed_from)) / 3600 from observed_intervals",
    )
    connection.close()

    assert 885 < hours < 895  # of 2,640 hours in 110 days


def test_the_committed_report_is_what_the_code_produces_from_the_seed(
    seeded: Settings, tmp_path: Path
) -> None:
    """Generated files are committed, so they can go stale. This is what keeps them honest."""
    if not COMMITTED_REPORT.exists():
        pytest.skip("no committed report in this checkout")

    build.generate(seeded, tmp_path / "report")

    fresh = {
        f.relative_to(tmp_path / "report"): f.read_bytes()
        for f in (tmp_path / "report").rglob("*")
        if f.is_file()
    }
    committed = {
        f.relative_to(COMMITTED_REPORT): f.read_bytes()
        for f in COMMITTED_REPORT.rglob("*")
        if f.is_file()
    }
    assert fresh.keys() == committed.keys()
    stale = [str(name) for name in fresh if fresh[name] != committed[name]]
    assert stale == [], "run `make showcase` and commit the result"


def _recovery_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "recover", REPO / "scripts" / "recover_from_git_history.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _digests(folder: Path) -> dict[str, str]:
    """A digest of every file's content. Compressed files are compared after unpacking: the
    same data compresses to different bytes under different versions of zlib."""
    digests = {}
    for file in sorted(folder.rglob("*")):
        if file.is_file():
            content = file.read_bytes()
            if file.suffix == ".gz":
                content = gzip.decompress(content)
            digests[str(file.relative_to(folder))] = hashlib.sha256(content).hexdigest()
    return digests


def test_the_seed_is_exactly_what_the_recovery_script_extracts_from_git_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = _recovery_script()
    in_this_clone = subprocess.run(
        ["git", "-C", str(REPO), "cat-file", "-e", f"{script.LEGACY_HEAD}^{{commit}}"],
        capture_output=True,
        check=False,
    )
    if in_this_clone.returncode != 0:
        pytest.skip("the 2022-23 history is not in this clone (shallow checkout?)")
    monkeypatch.setattr(script, "SEED_DIR", tmp_path / "seed")

    written, errors, repeats = script.recover_api_responses()
    legacy_rows = script.recover_legacy_table()
    script.recover_notebook_top_lists()

    assert (written, errors, repeats, legacy_rows) == (69, 2, 1, 2007)
    assert _digests(tmp_path / "seed") == _digests(SEED)


def test_the_reconciliation_ignores_data_that_arrived_later(tmp_path: Path) -> None:
    """Your own plays, and newer metadata of a track the old pipeline knew, change nothing.

    The newer metadata credits the track to an artist with another name, as happens when a
    band renames itself. The audit must keep measuring the old loader against what the
    response of the time said.
    """
    shutil.copytree(SEED, tmp_path / "data" / "seed")
    configured = tomllib.loads((REPO / "pyproject.toml").read_text())["tool"]["playlog"]
    settings = Settings(data_dir=tmp_path / "data", token_file=tmp_path / "t.json", **configured)
    warehouse.build(settings)
    connection = warehouse.connect(settings.warehouse_path, read_only=True)
    known = one(connection, "select min(track_id) from stg_recently_played")
    connection.close()

    renamed = track(known, artists=("A Band That Renamed Itself",))
    land_plays(
        settings,
        "2026-12-23 12:00",
        [play("2026-12-23 10:00", track("a-new-track")), play("2026-12-23 10:05", renamed)],
    )
    warehouse.build(settings)
    connection = warehouse.connect(settings.warehouse_path, read_only=True)
    (audit,) = rows(connection, dict(warehouse.sql_files("report"))["legacy_audit"])
    connection.close()

    assert (audit["fetched_but_never_stored"], audit["rows_with_wrong_artist"]) == (109, 62)
