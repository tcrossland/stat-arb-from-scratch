---
name: daily-check
description: Check whether the forward run's scheduled jobs on this host have run, what each did, and what changed since the run before. Covers the reversal daily job, the momentum job that follows it, and the two Sunday drift reports. Reports with a plot of each run's cumulative P&L, says what the figures do and don't show, and offers explanations of the terms behind them. Use when asked whether the daily job has run, finished or failed, what the latest ledger day made, or what changed in the run.
---

# Check the scheduled jobs

Read-only. Never start, stop or reload a job, never pull or change the job's clone, and never edit its files. `docs/daily-job.md` says how the jobs are set up and what each file holds; this skill only reads them.

Quote a figure or a decision only from a command run in this check, never from memory or an earlier answer. When explaining a trade, name the day its forecast was recorded, the open it was filled at and the ledger day it earned on.

## 1. Find the clone and the schedule

The jobs run from a clone used for nothing else. On macOS its path is in the daily job's launchd agent, as the folder holding `data/paper/daily.log`:

```bash
plutil -extract StandardOutPath raw ~/Library/LaunchAgents/local.stat-arb-forward.daily.plist
```

The clone is that path less `/data/paper/daily.log`. Call it `$CLONE` below. If there is no agent, look for cron lines with `crontab -l`, and if there are none, ask where the jobs run.

Each job's time is in its agent's `StartCalendarInterval`, in the host's local time:

```bash
for j in daily momentum drift momentum-drift; do f=~/Library/LaunchAgents/local.stat-arb-forward.$j.plist; [ -f "$f" ] && echo "$j: $(plutil -extract StartCalendarInterval json -o - "$f")"; done
```

The two drift reports have a `Weekday` (0 is Sunday) and run once a week, the momentum run's after the reversal run's. A job whose time today has not come yet has not missed its run: say when it is due.

## 2. Is a job running?

```bash
for j in daily momentum drift momentum-drift; do echo "$j: $(launchctl print gui/$(id -u)/local.stat-arb-forward.$j 2>&1 | grep -E '^\s*(state|runs|pid|last exit code) =' | tr -s ' \t' ' ' | tr '\n' ';')"; done
```

`state = running` with a `pid` means it is running now. The daily job then names its current stage in its log: each stage writes a start line and a `done in` line with the UTC time, and the stage with a start line and no end line is the one running. The download also prints `prices: N/515` as it goes.

```bash
grep -v '^prices: [0-9]*/' "$CLONE/data/paper/daily.log" | tail -n 15; tail -n 1 "$CLONE/data/paper/daily.log"
```

For the time a run takes, read `duration_seconds` from the run log's earlier lines rather than guessing; the download is most of it.

## 3. What each run did

Each run appends one line to its run log. List the latest runs with DuckDB, which shows `as_of` and `recorded_at` in the host's time zone (the file holds UTC):

```bash
duckdb -no-agent -markdown -c "SELECT as_of, recorded_at, status, message, due, processed, problems, reproduced, left(git_commit, 7) AS git_commit, git_dirty, snapshot, backup, duration_seconds, peak_memory_mb FROM read_json_auto('$CLONE/data/paper/runs.jsonl', union_by_name = true) ORDER BY as_of DESC LIMIT 4"
```

Columns a run log lacks, as older lines do, come back empty with `union_by_name`. Read today's line against the last run that processed a session:

- **status:** `done` or `nothing due` is a clean run. `refused`, `failed` or `incomplete` gives its reason in `message`, and "When a run refuses" in `docs/daily-job.md` says what each means.
- **problems** should be empty, `reproduced` should match the frozen path's id in every run that processed a session, and `git_dirty` should be false.
- **git_commit** changing between runs means the clone was updated. Name both commits and list what came in with `git -C "$CLONE" log --oneline <old>..<new>`.
- **backup** says whether the ledger was pushed. A failed backup does not fail the run, so report it even when the status is `done`.
- **No line for today** after the scheduled time, with the agent not running: the job never got past its start. The scheduler's log (`daily.log`) holds the error, and names one of two causes:
  - the run script stopped before the job started, often on a locked keychain;
  - an `AlreadyRunning` traceback: another run or a reproduction check run by hand held the job's lock when it started. Its session waits for the next run, which processes it late; say so, since the run's review lists late sessions.

  The momentum job's log (`momentum.log`) shows the same for its own lock.

**The momentum job** keeps a run log per path in `$CLONE/data/paper-momentum/<path>/runs.jsonl`, one folder per path beside `processed`, `reference` and `backup`, and its log in `$CLONE/data/paper-momentum/momentum.log`. Run the same query on each path's run log. It reads the sessions the reversal ledger recorded, so it can only be as far on as the daily job. `incomplete` means the session it waited for was not in the reversal ledger within the hour; the next run retries.

**The drift reports** write `$CLONE/reports/phase-06/drift/<last session>.md` for the reversal run and `$CLONE/reports/phase-08/forward/drift/<path>/<last session>.md` for each momentum path; the momentum one logs to `$CLONE/data/paper-momentum/drift.log`. On a Sunday after their times, check that each new report is there and read its Verdict section, and in a momentum path's report its section "Snapshots against the reversal run's".

## 4. What the new ledger day made

Run the ledger views of `notebooks/ledger.sql` from this checkout. The guide table they print on loading can be ignored. For the reversal run:

```bash
STATARB_LEDGER_ROOT="$CLONE" duckdb -no-agent -markdown -init notebooks/ledger.sql -c "FROM pnl ORDER BY date DESC LIMIT 3"
```

For a momentum path, `STATARB_LEDGER` names the path as `config/momentum_forward.toml` lists it, `total-return` or `residual`:

```bash
STATARB_LEDGER_ROOT="$CLONE" STATARB_LEDGER=<path> duckdb -no-agent -markdown -init notebooks/ledger.sql -c "FROM pnl ORDER BY date DESC LIMIT 3"
```

For the latest ledger day, report the net P&L and its costs and borrow from `pnl`, the long and short totals from `earned` grouped by `side`, the largest names and sectors from `earned`, and the book after the open from `exposure`. `health` shows each day's optimiser status, missing returns and commit. A ledger day earns from the previous ledger day's open to its own open, on the book filled at that previous open, which was decided on the `expected_move` recorded at the close of the ledger day before it.

Each processed session also writes a note: `$CLONE/reports/phase-06/daily/<session>.md` for the reversal run, and `$CLONE/reports/phase-08/forward/daily/<path>/<session>.md` for each momentum path. Check it is there. Notes the job has written and the weekly pull request has not yet taken show in `git -C "$CLONE" status --short`.

## 5. Plot the cumulative P&L

Fill the chart template beside this file with every ledger day of the three runs, one row a day:

```bash
T=.claude/skills/daily-check/cumulative-pnl.html
sed '/^__ROWS__$/,$d' $T; for p in reversal total-return residual; do STATARB_LEDGER_ROOT="$CLONE" STATARB_LEDGER=$p duckdb -no-agent -csv -noheader -init notebooks/ledger.sql -c "SELECT '$p' AS path, strftime(date, '%Y-%m-%d') AS date, round(cumulative_net_usd)::BIGINT AS cum FROM pnl ORDER BY date" 2>/dev/null | grep "^$p,"; done | awk -F, '{ v[$1, $2] = $3; d[$2] } END { for (k in d) print k "," v["reversal", k] "," v["total-return", k] "," v["residual", k] }' | sort; sed '1,/^__ROWS__$/d' $T
```

Pass the output, unchanged, to the inline widget tool (`show_widget`, after its `read_me`). It joins consecutive ledger days with a solid line, weekends included, and dots the line across a weekday that has none. Check each such weekday is a market holiday: a missing session would be dotted the same way. A run that is behind the others has an empty cell, and its line stops early.

Without a widget tool, draw one line chart in whatever chart tool there is, with `date` across and a line for each run, and pass on what it says about gaps. Without either, give a table of each run's latest, peak and low. The filled template holds ledger figures, so never save it in the repository.

## 6. Interpret

Say in a few sentences what the figures show and what they don't:

- **Scale.** Give each cumulative figure as a share of capital: `book_size` in `config/paper.toml` and `config/momentum_forward.toml`.
- **What moved it.** Say how much of each total came from the last few ledger days, and whether a side, a sector or a few names carried the latest one. A path at a new high or low is a fact about the line, not a trend.
- **Against the backtest.** Quote the Verdict of each run's latest drift report, with its date. This is the question the forward run answers.
- **What it can't say.** A run of a few weeks can't tell an edge from luck: the Sharpe ratio's standard error is about 1/√(years run). Don't call a run good or bad on its P&L alone, and don't annualise it.
- **Market exposure.** The momentum paths are dollar-neutral, not beta-neutral. Unless the drift reports measure market exposure, say it is not measured.

## 7. Report

Lead with the answer for each job: run or not, and its status. Then, in a short list, what changed since the run before: the sessions processed, the commit, the snapshot, the backup, the duration and peak memory against earlier runs, and the new ledger day's figures. Then the plot and the interpretation. Say what was not checked.

The ledger's figures derive from licensed market data (decision record 0003). Give them in the chat only, never in a commit, a pull request or anywhere public.

## 8. Offer something to learn

End the report with a numbered list of two to four topics that this check's figures raise, each a line saying which figure raises it, and ask which to explain. Write the offer in the report rather than in a question dialog, which can hide the report. Skip topics already explained in the conversation.

| What the check showed | Topic to offer |
|---|---|
| Any cumulative figure | Sharpe ratio and its standard error, and why a short run says little |
| Momentum's swings, or one sector carrying a day | Beta, and dollar-neutral against beta-neutral |
| Costs large or small next to gross | Turnover, spread, impact, commission and borrow |
| A drift verdict or an information coefficient | Information coefficient, and what "within the backtest's range" tests |
| A fall from a peak | Drawdown, its depth and length |
| A sharp difference between the runs | Reversal against momentum, or total-return against residual momentum |
| The fill and earning days | Look-ahead, and why a book is filled at the next open |

When the user picks one, teach it from the start: a definition in plain words, then a worked example with a figure from this check, then why it matters for this project. Take the project's definition from `docs/glossary.md` and link it.
