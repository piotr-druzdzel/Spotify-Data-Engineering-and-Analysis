from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from playlog import cli, spotify, warehouse
from playlog.config import Settings
from playlog.spotify.auth import Token, TokenStore
from tests.factories import land_plays, play, stream, track

runner = CliRunner()


@pytest.fixture
def project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Settings:
    """Point the command line at an empty project through the environment, as a user would."""
    monkeypatch.setenv("PLAYLOG_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PLAYLOG_TOKEN_FILE", str(tmp_path / "config" / "token.json"))
    monkeypatch.setenv("PLAYLOG_TIMEZONE", "Europe/Warsaw")
    monkeypatch.setenv("PLAYLOG_REPORT_DIR", str(tmp_path / "default-report"))
    return Settings()


@pytest.fixture
def with_plays(project: Settings) -> Settings:
    land_plays(
        project,
        "2026-01-05 12:00",
        [play("2026-01-05 09:00", track("t1")), play("2026-01-05 09:04", track("t2"))],
        after="2026-01-04 12:00",
    )
    return project


def log_in(settings: Settings, *, days_ago: int = 1) -> None:
    now = datetime.now(UTC)
    TokenStore(settings.token_file).save(
        Token(
            access_token="access",
            refresh_token="refresh",
            expires_at=now + timedelta(hours=1),
            authorized_at=now - timedelta(days=days_ago),
        )
    )


class FakeClient:
    def __init__(self, items: list[dict[str, Any]]) -> None:
        self.items = items
        self.paths: list[str] = []

    def get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self.paths.append(path)
        return {"items": self.items, "next": None, "limit": 50}


def test_build_check_and_report_run_one_after_the_other(
    with_plays: Settings, tmp_path: Path
) -> None:
    built = runner.invoke(cli.app, ["build"])
    checked = runner.invoke(cli.app, ["check"])
    reported = runner.invoke(cli.app, ["report", "--out", str(tmp_path / "out")])

    assert built.exit_code == 0, built.output
    assert "warehouse rebuilt: 2 plays, 2 tracks" in built.output
    assert checked.exit_code == 0, checked.output
    assert checked.output.count("pass") == len(warehouse.sql_files("checks"))
    assert reported.exit_code == 0, reported.output
    assert (tmp_path / "out" / "README.md").exists()


def test_run_does_everything_and_skips_the_ingest_when_nobody_is_logged_in(
    with_plays: Settings, tmp_path: Path
) -> None:
    result = runner.invoke(cli.app, ["run", "--out", str(tmp_path / "out")])

    assert result.exit_code == 0, result.output
    assert "not logged in: skipping the ingest" in result.output
    assert (tmp_path / "out" / "README.md").exists()


def test_run_still_builds_and_reports_when_the_ingest_fails_and_ends_with_an_error(
    with_plays: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither a build nor a report needs the network. A scheduler still has to see the failure."""
    from playlog.errors import LoginExpiredError

    log_in(with_plays)

    def expired(settings: Settings) -> object:
        raise LoginExpiredError("The stored login is no longer valid. Run `playlog login` again.")

    monkeypatch.setattr(spotify, "connect", expired)

    result = runner.invoke(cli.app, ["run", "--out", str(tmp_path / "out")])

    assert result.exit_code == 1
    assert "Ingest failed: The stored login is no longer valid" in result.output
    assert "warehouse rebuilt: 2 plays" in result.output
    assert (tmp_path / "out" / "README.md").exists()


def test_run_ingests_first_when_logged_in(
    with_plays: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_in(with_plays)
    client = FakeClient([play("2026-01-06 08:00", track("t3"))])
    monkeypatch.setattr(spotify, "connect", lambda settings: client)

    result = runner.invoke(cli.app, ["run", "--out", str(tmp_path / "out")])

    assert result.exit_code == 0, result.output
    assert client.paths == ["/me/player/recently-played"]
    assert "recently_played: 1 items in 1 new files" in result.output
    assert "warehouse rebuilt: 3 plays" in result.output


def corrupt(settings: Settings) -> None:
    connection = warehouse.connect(settings.warehouse_path)
    connection.execute("insert into fct_plays select * from fct_plays limit 1")
    connection.close()


def test_check_exits_with_an_error_when_a_check_fails(with_plays: Settings) -> None:
    runner.invoke(cli.app, ["build"])
    corrupt(with_plays)

    result = runner.invoke(cli.app, ["check"])

    assert result.exit_code == 1
    assert "FAIL  plays_have_a_unique_key: 1 rows" in result.output


def test_no_report_is_written_from_data_that_fails_its_checks(
    with_plays: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_run_build", lambda settings: None)
    warehouse.build(with_plays)
    corrupt(with_plays)

    result = runner.invoke(cli.app, ["run", "--out", str(tmp_path / "out")])

    assert result.exit_code == 1
    assert "Data-quality checks failed. The report was not written." in result.output
    assert not (tmp_path / "out").exists()


def test_checking_before_building_explains_what_to_do(project: Settings) -> None:
    result = runner.invoke(cli.app, ["check"])

    assert result.exit_code == 1
    assert "Error: There is no warehouse yet. Run `playlog build` first." in result.output


def test_a_report_can_be_limited_to_one_year(project: Settings, tmp_path: Path) -> None:
    source = tmp_path / "Streaming_History_Audio_2025-2026_0.json"
    source.write_text(
        json.dumps([stream("2025-06-01 18:00", "a"), stream("2026-06-01 18:00", "b")])
    )
    imported = runner.invoke(cli.app, ["import-export", str(source)])
    runner.invoke(cli.app, ["build"])

    result = runner.invoke(cli.app, ["report", "--year", "2025", "--out", str(tmp_path / "out")])

    assert imported.exit_code == 0, imported.output
    assert (
        "imported 2 streams from 1 files (2 of them music). IP addresses were not copied."
        in imported.output
    )
    assert result.exit_code == 0, result.output
    report = (tmp_path / "out" / "README.md").read_text()
    # The year that was asked for, clipped to where the data begins.
    assert "**1 Jun 2025 – 31 Dec 2025** · 214 days" in report
    assert "| 1 | 0.1 h | 1 | 1 | 1 | 1 |" in report  # the play of 2026 is not in it


def test_a_report_for_a_period_without_plays_is_an_error_not_an_empty_file(
    with_plays: Settings, tmp_path: Path
) -> None:
    runner.invoke(cli.app, ["build"])

    result = runner.invoke(
        cli.app,
        ["report", "--from", "2030-01-01", "--to", "2030-12-31", "--out", str(tmp_path / "out")],
    )

    assert result.exit_code == 1
    assert "Error: No plays between" in result.output


def test_status_describes_a_fresh_project(project: Settings) -> None:
    result = runner.invoke(cli.app, ["status"])

    assert result.exit_code == 0, result.output
    assert "timezone        Europe/Warsaw" in result.output
    assert "client id       not set" in result.output
    assert "login           not logged in" in result.output
    assert "warehouse       not built" in result.output


def test_status_shows_how_long_the_login_still_lasts(project: Settings) -> None:
    log_in(project, days_ago=0)
    assert "login           valid for 180 more days" in runner.invoke(cli.app, ["status"]).output

    log_in(project, days_ago=170)
    assert "login           valid for 10 more days" in runner.invoke(cli.app, ["status"]).output


def test_status_says_plainly_when_the_login_has_expired_or_cannot_be_read(
    project: Settings,
) -> None:
    log_in(project, days_ago=400)
    expired = runner.invoke(cli.app, ["status"])

    project.token_file.write_text("{ not a token")
    damaged = runner.invoke(cli.app, ["status"])

    assert "login           expired: run `playlog login`" in expired.output
    assert "days left" not in expired.output  # never "-220 days left"
    assert damaged.exit_code == 0, damaged.output  # the rest of the status is still worth seeing
    assert "login           unusable" in damaged.output
    assert "warehouse       not built" in damaged.output


def test_commands_that_need_spotify_explain_how_to_set_the_client_id(project: Settings) -> None:
    for command in (["login"], ["ingest"], ["ingest", "top", "saved"]):
        result = runner.invoke(cli.app, command)

        assert result.exit_code == 1
        assert "Error: No client id." in result.output
        assert "PLAYLOG_CLIENT_ID" in result.output
        assert "Traceback" not in result.output


def test_ingest_fetches_only_what_was_asked_for(
    project: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = FakeClient([])
    monkeypatch.setattr(spotify, "connect", lambda settings: client)

    result = runner.invoke(cli.app, ["ingest", "saved"])

    assert result.exit_code == 0, result.output
    assert client.paths == ["/me/tracks"]
    assert "saved_tracks: 0 items in 1 new files" in result.output


def test_ingest_warns_when_the_login_is_about_to_expire(
    project: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    log_in(project, days_ago=170)
    monkeypatch.setattr(spotify, "connect", lambda settings: FakeClient([]))

    runner.invoke(cli.app, ["ingest"])

    assert "the login expires in 10 days" in caplog.text


def test_a_year_and_a_date_range_cannot_be_combined(with_plays: Settings) -> None:
    runner.invoke(cli.app, ["build"])

    both = runner.invoke(cli.app, ["report", "--year", "2026", "--from", "2026-01-01"])
    absurd = runner.invoke(cli.app, ["report", "--year", "10000"])

    assert both.exit_code == 1
    assert "Use either --year or --from/--to, not both." in both.output
    assert absurd.exit_code == 2  # refused by the parser, not a traceback from the date arithmetic
    assert "Traceback" not in absurd.output


def test_a_misspelt_setting_in_the_project_file_stops_every_command(project: Settings) -> None:
    Path("pyproject.toml").write_text('[tool.playlog]\ntimezon = "Europe/Warsaw"\n')

    result = runner.invoke(cli.app, ["status"])

    assert result.exit_code == 1
    assert "Unknown setting in [tool.playlog] of pyproject.toml: timezon" in result.output


def test_an_unknown_dataset_is_rejected_by_the_parser(project: Settings) -> None:
    result = runner.invoke(cli.app, ["ingest", "everything"])

    assert result.exit_code == 2


def test_importing_from_a_path_that_does_not_exist_is_a_clean_error(
    project: Settings, tmp_path: Path
) -> None:
    result = runner.invoke(cli.app, ["import-export", str(tmp_path / "nothing-here")])

    assert result.exit_code == 1
    assert "Error:" in result.output
    assert "Traceback" not in result.output


def test_enrich_has_nothing_to_do_when_every_track_is_known(with_plays: Settings) -> None:
    result = runner.invoke(cli.app, ["enrich"])

    assert result.exit_code == 0, result.output
    assert "Nothing to enrich" in result.output


def test_enrich_looks_at_what_is_on_disk_not_at_the_last_build(
    with_plays: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Import an export after the last build, then enrich: the new tracks must be found."""
    runner.invoke(cli.app, ["build"])
    source = tmp_path / "Streaming_History_Audio_2025_0.json"
    source.write_text(
        json.dumps([stream("2025-06-01 18:00", "A" * 22), stream("2025-06-02 18:00", "B" * 22)])
    )
    runner.invoke(cli.app, ["import-export", str(source)])

    class Lookup:
        def get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
            return {
                "tracks": [track(i, duration_ms=200_000) for i in (params or {})["ids"].split(",")]
            }

    monkeypatch.setattr(spotify, "connect", lambda settings: Lookup())

    first = runner.invoke(cli.app, ["enrich"])
    second = runner.invoke(cli.app, ["enrich"])

    assert first.exit_code == 0, first.output
    assert "found metadata for 2 of 2 tracks" in first.output
    # ... and the warehouse already shows it: no separate build needed, nothing left to ask.
    assert "Nothing to enrich" in second.output


def test_what_enrich_fetched_before_a_failure_is_kept_and_not_asked_for_again(
    project: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from playlog.errors import QuotaExceededError

    source = tmp_path / "Streaming_History_Audio_2025_0.json"
    source.write_text(
        json.dumps([stream(f"2025-06-01 18:{n:02d}", f"{n:022d}") for n in range(60)])
    )
    runner.invoke(cli.app, ["import-export", str(source)])
    asked: list[int] = []

    class Rationed:
        def get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
            ids = (params or {})["ids"].split(",")
            if asked:
                raise QuotaExceededError(3600)
            asked.append(len(ids))
            return {"tracks": [track(i) for i in ids]}

    monkeypatch.setattr(spotify, "connect", lambda settings: Rationed())

    failed = runner.invoke(cli.app, ["enrich"])
    asked.clear()
    resumed = runner.invoke(cli.app, ["enrich"])

    assert failed.exit_code == 1
    assert "quota exceeded" in failed.output
    assert "found metadata for 10 of 10 tracks" in resumed.output  # only the ten that were left


def test_logout_removes_the_token(project: Settings) -> None:
    log_in(project)

    first = runner.invoke(cli.app, ["logout"])
    second = runner.invoke(cli.app, ["logout"])

    assert "Logged out." in first.output
    assert "There was no stored login." in second.output
    assert not project.token_file.exists()


def test_a_configuration_mistake_is_named(
    project: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PLAYLOG_REDIRECT_URI", "http://localhost:8888/callback")

    result = runner.invoke(cli.app, ["build"])

    assert result.exit_code == 1
    assert "Error: Invalid configuration: redirect_uri" in result.output
    assert "'localhost' is rejected by Spotify" in result.output


def test_the_report_goes_to_the_configured_folder_unless_told_otherwise(
    with_plays: Settings,
) -> None:
    runner.invoke(cli.app, ["build"])

    result = runner.invoke(cli.app, ["report"])

    assert result.exit_code == 0, result.output
    assert (with_plays.report_dir / "README.md").exists()


def test_a_crash_never_prints_local_variables() -> None:
    """Typer can decorate a traceback with the values of local variables. One of them, sooner
    or later, is an access token."""
    assert cli.app.pretty_exceptions_show_locals is False
