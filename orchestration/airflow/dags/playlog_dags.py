"""Airflow 3 DAGs for playlog. Optional: a cron line does the same job (see the README).

Two DAGs, because the two jobs run on different clocks:

* ``playlog_ingest`` runs every hour. The API only remembers the last 50 plays, so the ingest
  has to come round before 50 new ones have piled up.
* ``playlog_report`` runs once a day and rebuilds everything downstream of the raw files.

What differs from the DAG this project had in 2022, and why:

* ``catchup=False``. The API has no time travel: a run "for last Tuesday" would fetch today's
  plays. The old DAG had a start date in the past and no catchup setting, so switching it on
  would have queued one run for every day since, each fetching the same thing.
* No task looks at the run's logical date. The ingest is driven by a cursor it reads from the
  data already on disk, which is what makes a retry or a manual re-run harmless.
* The file contains no logic and imports nothing heavy at the top (the scheduler parses it
  constantly). Each task calls one function of the library, which is tested without Airflow.
* A problem that a retry cannot fix (no login, an expired login, a failed data-quality check)
  fails the run at once. Everything else, including Spotify's login service being briefly
  unreachable, is retried.

Deployment: install the ``playlog`` package where the tasks run and set PLAYLOG_DATA_DIR,
PLAYLOG_REPORT_DIR, PLAYLOG_TOKEN_FILE, PLAYLOG_CLIENT_ID and PLAYLOG_TIMEZONE there. Use
absolute paths: a worker does not start in the project folder. Log in once with
``playlog login``; the login lasts 180 days.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from airflow.sdk import dag, task
from airflow.sdk.exceptions import AirflowFailException

DEFAULT_ARGS = {
    "retries": 2,
    "retry_delay": timedelta(minutes=5),
    "retry_exponential_backoff": True,
}
START_DATE = datetime(2026, 1, 1, tzinfo=UTC)


@dag(
    dag_id="playlog_ingest",
    schedule="7 * * * *",
    start_date=START_DATE,
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    tags=["playlog"],
    doc_md=__doc__,
)
def playlog_ingest() -> None:
    @task
    def recently_played() -> int:
        import logging

        from playlog import ingest, spotify
        from playlog.config import Settings
        from playlog.errors import LoginExpiredError, NotLoggedInError
        from playlog.spotify.auth import utc_now

        settings = Settings()
        try:
            result = ingest.ingest_recently_played(
                spotify.connect(settings), settings, now=utc_now()
            )
        except (LoginExpiredError, NotLoggedInError) as error:
            # Only a person at a browser can fix a login. Retrying would just hide it for longer.
            raise AirflowFailException(str(error)) from error

        days_left = spotify.login_days_left(settings)
        if days_left is not None and days_left <= 14:
            logging.getLogger(__name__).warning(
                "The Spotify login expires in %d days. Run `playlog login` before then.", days_left
            )
        return result.items

    recently_played()


@dag(
    dag_id="playlog_report",
    schedule="30 5 * * *",
    start_date=START_DATE,
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    tags=["playlog"],
    doc_md=__doc__,
)
def playlog_report() -> None:
    @task
    def build() -> dict[str, int]:
        from playlog import warehouse
        from playlog.config import Settings

        return warehouse.build(Settings())

    @task(retries=0)
    def check() -> int:
        from playlog import warehouse
        from playlog.config import Settings

        connection = warehouse.connect(Settings().warehouse_path, read_only=True)
        try:
            results = warehouse.run_checks(connection)
        finally:
            connection.close()
        failed = [
            f"{result.name} ({result.violations} rows)" for result in results if not result.passed
        ]
        if failed:
            raise AirflowFailException("Data-quality checks failed: " + ", ".join(failed))
        return len(results)

    @task
    def report() -> str:
        from playlog.config import Settings
        from playlog.report import build as report_build

        settings = Settings()
        return str(report_build.generate(settings, settings.report_dir))

    build() >> check() >> report()


playlog_ingest()
playlog_report()
