# playlog

A small data pipeline for one person's listening history: it lands raw data from Spotify, rebuilds a local DuckDB warehouse from it, checks the result and writes a report.

I first built this in December 2022 as an exercise: a script, a SQLite file and an Airflow DAG. Four years later I rebuilt it from the ground up. The first version turned out to have lost data without saying so, and it could never have run unattended. Both stories are below, because the reasons are more instructive than the fix.

![Heatmap of minutes of music per observed hour, by weekday and hour. Saturdays and Sunday mornings are drawn hollow: they were hardly ever observed.](reports/latest/img/listening-clock.svg)

![Plays per day from December 2022 to March 2023. A strip under the columns marks the days the collector observed in full or in part.](reports/latest/img/timeline.svg)

## What the data says

Winter 2022–23, 110 days, from the [full report](reports/latest/README.md). The pipeline of the time saw about a third of that period, so every count is a lower bound.

- **At least 2,194 plays of 1,673 tracks by 938 artists**, about 145 hours of music.
- **Wide rather than deep.** The ten artists I listened to longest account for only 13% of the listening time, and two plays in three started from a playlist. At the top are Scorpions, Leonard Cohen and Ludovico Einaudi, with a little over two hours each.
- **Old and new in equal measure.** Half of the plays come from albums released in 2009 or later, and 27% from before 1990.
- **Tastes move.** Of the twenty most played artists of 2013–2022, six are still in the top twenty here and five do not appear at all.
- **What it cannot say is when I listen.** The pipeline observed 41% of the working week but only 15% of the weekends. The hollow cells in the first chart are hours nobody was watching, not quiet hours. A first draft of this analysis read them as "less music at weekends".

The second chart shows where the gaps come from. Fourteen days stop at exactly 50 plays: that is the limit of the API, not a habit. The strip under the columns marks the days the pipeline actually observed.

## How it works

```mermaid
flowchart LR
    api["Web API<br/>recent plays, top items, library"] -->|playlog ingest| raw
    export["Privacy export<br/>complete streaming history"] -->|playlog import-export| raw
    history["git history<br/>of the 2022 version"] -->|recovery script| seed
    seed[("data/seed<br/>committed")] --> warehouse
    raw[("data/raw<br/>local only")] --> warehouse
    warehouse[("DuckDB warehouse<br/>rebuilt on every run")] --> checks{"13 data-quality<br/>checks"}
    checks -->|all pass| report["reports/latest<br/>Markdown + SVG"]
```

Four decisions shape everything else:

1. **Raw data is stored untouched and never updated.** Every API response becomes one file. Nothing is parsed on the way in, so a bug in a transformation can be fixed and replayed, and a field nobody needed in 2022 is still there in 2026.
2. **The warehouse is a build artifact.** `playlog build` recreates it from the raw files in well under a second. There is no incremental state to drift, and deleting the database loses nothing.
3. **Idempotency comes from the data model, not from the loader.** Consecutive fetches overlap, so the same play arrives several times. Staging deduplicates on the natural key (when the play ended, which track). The loader does not try to be clever.
4. **The pipeline keeps track of what it could not see.** Each fetch vouches for a stretch of time. The report states how much of the period was observed, marks the hours that were not, and words its findings accordingly.

## Run it

You need [uv](https://docs.astral.sh/uv/). No account and no credentials: the repository ships the 2022–23 data as a seed.

```bash
uv sync --locked
uv run playlog run     # build the warehouse, run the checks, write reports/local
```

`reports/local` is ignored by git, so a report of your own data never ends up in a commit. The [report in this repository](reports/latest/README.md) is built from the seed alone by `make showcase`.

## Use your own data

The seed is my listening history. To analyse only your own, put `PLAYLOG_INCLUDE_SEED=false` into `.env`.

There are two sources, and they are good at different things.

**The privacy export** is the complete record: every stream since the account was created, with the exact time listened. Request "Extended streaming history" on your Spotify [privacy page](https://www.spotify.com/account/privacy/); the download link arrives by email and can take days.

```bash
uv run playlog import-export ~/Downloads/my_spotify_data.zip
uv run playlog run
uv run playlog report --year 2026 --out reports/2026
```

The import keeps an allow-list of fields. The IP address that every record of the export carries is never copied.

**The API** remembers only the last 50 plays, so it is for topping up between exports. It also provides what the export lacks: track metadata, Spotify's own ranking of your top tracks and artists, and your saved library.

1. Create an app in the [developer dashboard](https://developer.spotify.com/dashboard). The owner needs Spotify Premium. Register the redirect URI `http://127.0.0.1:8888/callback`, and pick a name without "Spotify" in it, as their policy asks.
2. Copy `.env.example` to `.env` and paste the app's Client ID. There is no client secret: the login uses PKCE.
3. Log in and fetch:

```bash
uv run playlog login                     # opens the browser, once every 180 days
uv run playlog ingest recent top saved
uv run playlog enrich                    # metadata for tracks only the export knows
uv run playlog run
```

To keep collecting, run `playlog ingest` every hour, from cron (`7 * * * * cd /path/to/repo && uv run playlog ingest`) or with the Airflow DAGs in [orchestration/airflow](orchestration/airflow/dags/playlog_dags.py).

## What rebuilding it found in the 2022 version

The old pipeline overwrote `data.json` with the latest API response on every run and committed it. The git history therefore still holds 72 versions of that file: 69 real responses, two error messages and one commit that only changed the file's mode. [A script](scripts/recover_from_git_history.py) replays the responses through the new pipeline, and a reconciliation query compares the result with the old SQLite table.

| 2022 | What it caused | Now |
|:---|:---|:---|
| A one-hour access token pasted into `.env` by hand | The pipeline could not run unattended. The Airflow DAG was decoration. | OAuth with PKCE; the token renews itself |
| `to_sql(if_exists="append")` inside a bare `except:` | One already-known play made the database reject the whole batch, and the `except` reported it as "data already exists". **109 plays were fetched and never stored.** | Land everything, deduplicate in SQL |
| Artist taken from the album | A compilation became the artist "Various Artists", which tied for the most played "artist" in the database. 62 rows carry the wrong name. | First artist credited on the track |
| "Everything from the last 24 hours", once a day | The API returns 50 plays at most. 39 of the 69 responses came back full; whatever was older is gone. | A cursor read from the data, hourly runs, and a report that shows the gaps |
| A check that every play is "from today or yesterday", comparing local time with UTC | Fails for a late run or around midnight | Checks for invariants that always hold, such as "no play is in the future" |
| A status code that was printed and then ignored | An expired token overwrote the last good `data.json` with an error message, twice | Every kind of failure has one explicit answer |
| Two access tokens committed in a code comment | Still in the public history. They expired within the hour, but "removed in a later commit" is not removed. | A secret scanner in pre-commit, with a rule that is tested against that very leak |
| A SQLite file committed after every run | 55 of 106 commits change nothing but data, much of it as binary diffs | Raw data stays local; one small static seed is versioned |
| No lockfile, no tests | Three years later nothing installed, and the DAG imported modules Airflow has since removed | A lockfile, more than 370 tests, CI on three Python versions |

## Limits worth knowing

- **50 plays.** The API has no history beyond that. Only the privacy export is complete.
- **180 days.** The login expires half a year after it was granted, and renewing the token does not extend it. `playlog status` shows the days left.
- **A browser.** Logging in needs a browser on the machine that runs `playlog login`.
- **Estimated listening time.** The API reports when a play ended, not how long it lasted. For API plays the time is the track's length, capped by the time since the previous play ended.
- **Fields Spotify plans to remove.** Its February 2026 changelog lists track popularity and artist genres as removed, yet in December 2026 the API still returned both. The pipeline keeps the last popularity score it saw, so the history survives the removal. Genres are not analysed yet.
- **One timezone.** Hours and weekdays use the single timezone set in `pyproject.toml`.
- **Spotify's terms.** This is personal, non-commercial use of my own data, and it is not affiliated with Spotify. Their [developer policy](https://developer.spotify.com/policy) restricts what may be done with API data, including analysing it. Read it before pointing this at your account. The privacy export is your own data and not subject to it.

## Development

```bash
make ci                          # lint, type-check, test
uvx pre-commit install           # the same checks, plus the secret scanner, on every commit
```

```
src/playlog/
  landing.py        the raw zone: one file per API response
  ingest.py         API -> raw
  export.py         privacy export -> raw, with the field allow-list
  spotify/          login (PKCE) and the API client (timeouts, retries, rate limits)
  warehouse.py      raw -> DuckDB; runs the models and the checks
  sql/models/       staging, track dimension, observation windows, plays, sessions
  sql/checks/       one query per rule; it returns the rows that break it
  sql/report/       one query per chart or table
  report/           SVG charts and the Markdown template
  cli.py            the commands
scripts/            recovery of the seed data from git history
orchestration/      optional Airflow 3 DAGs, tested in their own CI job
tests/              unit tests on invented data, end-to-end tests on the seed
```

A few of the tests are worth a look for what they protect:

- [tests/test_warehouse.py](tests/test_warehouse.py) tests the SQL models through their behaviour, including the two bugs of 2022 as regression tests.
- [tests/test_checks.py](tests/test_checks.py) proves that every data-quality check can fail.
- [tests/test_seed.py](tests/test_seed.py) rebuilds the real data, pins its numbers and fails when the committed report is out of date.

## License

The code is available under the MIT licence, see [`LICENSE`](LICENSE). The licence does not cover [`data/seed/`](data/seed): it is my own listening history, and the track and artist data in it come from Spotify.
