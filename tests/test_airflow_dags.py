"""The DAGs are checked for what a scheduler would trip over: do they load, and are they wired
and configured the way their docstring promises?

Airflow is not a dependency of this project, so these tests are skipped unless it is installed.
To run them in a throwaway environment (AIRFLOW_HOME keeps Airflow from creating ``~/airflow``)::

    AIRFLOW_HOME="$(mktemp -d)" uv run --isolated --no-project --python 3.13 \
        --with "apache-airflow==3.4.1" --with pytest --with-editable . \
        pytest tests/test_airflow_dags.py

The CI runs exactly this in a job of its own, with the Airflow version pinned in the workflow.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("airflow", reason="Airflow is optional, see orchestration/airflow")

DAG_FOLDER = Path(__file__).resolve().parents[1] / "orchestration" / "airflow" / "dags"

pytestmark = pytest.mark.filterwarnings("ignore")


@pytest.fixture(scope="module")
def dags() -> dict[str, Any]:
    from airflow.dag_processing.dagbag import DagBag

    bag = DagBag(dag_folder=str(DAG_FOLDER))
    assert bag.import_errors == {}
    return dict(bag.dags)


def test_both_dags_load(dags: dict[str, Any]) -> None:
    assert set(dags) == {"playlog_ingest", "playlog_report"}


@pytest.mark.parametrize("dag_id", ["playlog_ingest", "playlog_report"])
def test_a_dag_never_backfills_and_never_overlaps_itself(dags: dict[str, Any], dag_id: str) -> None:
    dag = dags[dag_id]

    assert dag.catchup is False
    assert dag.max_active_runs == 1
    assert dag.default_args["retries"] == 2


def test_the_ingest_runs_hourly_because_the_api_only_remembers_fifty_plays(
    dags: dict[str, Any],
) -> None:
    dag = dags["playlog_ingest"]

    assert dag.schedule == "7 * * * *"
    assert set(dag.task_dict) == {"recently_played"}


def test_the_report_is_only_written_after_the_checks_have_passed(dags: dict[str, Any]) -> None:
    tasks = dags["playlog_report"].task_dict

    assert set(tasks) == {"build", "check", "report"}
    assert tasks["check"].upstream_task_ids == {"build"}
    assert tasks["report"].upstream_task_ids == {"check"}
    assert tasks["check"].retries == 0  # a retry cannot repair data


def test_only_a_missing_or_expired_login_stops_the_ingest_without_a_retry() -> None:
    """A login service that is briefly unreachable must be retried, not reported as fatal."""
    source = (DAG_FOLDER / "playlog_dags.py").read_text()

    assert "except (LoginExpiredError, NotLoggedInError) as error:" in source
    assert "except AuthError" not in source
