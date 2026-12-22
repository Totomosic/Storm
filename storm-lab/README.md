# Storm Lab

A small, agent-accessible dashboard for head-to-head testing of the classical **Totomosic/Storm** chess engine. It does not modify the Arena, its binaries, or its checkout. Production setup and the optional reverse-proxy snippet are in [deploy/README.md](deploy/README.md).

## First run

Install with the provided systemd unit. Open the private local/Tailscale/HTTPS URL supplied by the operator. Enter the service token (deliberately not stored in browser storage). Paste a candidate Git SHA, choose the suite and pairs, then **Queue experiment**. Watch the build and results in the same view. Each opening is played twice with colors reversed at each control. Defaults: 4 pairs × 3 controls (100, 500, 1000 ms) = 24 games. Smaller runs are best for smoke testing. The per-game ply cap is counted *after* the opening.

The baseline is the latest **origin/codex** when the job **starts**, not necessarily the deployed Arena binary or GitHub's default branch. The candidate must be an unambiguous 7–40 hex commit reachable from the public repository's normal fetched heads. Once resolved, both SHAs are immutable for this job; compiler, flags, architecture, binary SHA256 and book SHA256 are recorded. Same-SHA comparisons are allowed and useful as timing controls. A new local patch must already exist as an eligible trusted commit before submission. Not every historical revision is build-compatible: unsupported NNUE or dependency/layout changes fail explicitly. No arbitrary commands, branches, patch uploads or private Git URLs are accepted.

**Pull request mode:** choose **Pull request**, refresh the open PR list, then select the PR and review its full head SHA. Only open PRs whose head is in the Storm repository and whose base is Storm's `codex` branch are eligible; forks and other base branches are listed as unsupported. The server verifies the selection before accepting a job and rechecks it when the worker starts. If the PR head changes, refresh and explicitly select the new revision. PR mode requires a separately installed GitHub comment credential; without it, commit mode still works.

Submitting in PR mode explicitly authorizes the lab to post the selected job's identifiers, requested and resolved commit SHAs, experiment settings, status, numerical results and advisory recommendation as comments on that public GitHub PR. It attempts one start comment and one final report, with bounded delivery attempts and visible delivery state in the dashboard and API. It does not include credentials, private URLs, raw logs or arbitrary error text, and it never merges or approves a PR automatically. The requested PR base is recorded separately from the resolved latest `origin/codex`; if the tested or current PR revisions do not match, the report withholds a firm recommendation. Do not mistake a finished run with capped games for a fully decided result.

**Standard** samples an ordinary opening book. **Imbalanced** samples a separately curated book of asymmetric positions; consult the named openings and themes in job results. Using the same seed, suite and pair count replays the same openings at each control. Compare jobs within a suite; don't pool the two books into a supposed single strength result.

## Reading results

- **Wins/draws/losses** use the candidate's perspective. Unfinished ply caps are *not* adjudicated draws. The detail contains decided-only scores, score bounds with caps treated as losses/wins, and a paired score/95% opening-pair bootstrap interval when enough fully resolved pairs exist. Running results are explicitly partial. More openings give more information than repeating a single position.
- **Game NPS** is total reported nodes divided by total reported engine search seconds across matched samples for each engine. It isn't an average of raw UCI NPS numbers; missing UCI telemetry is not invented. Percent change is candidate/baseline − 1. Different positions may reach different trees.
- **Common-root NPS** measures both engines separately at the same frozen positions and 100,000-node limits with order alternating by root. It uses engine-reported search time, not a CPU profiler, and a change may still alter the searched tree. Background load, short clocks, CPU scaling and a one-core shared VM affect timing. Keep strength and speed conclusions separate.
- Search bounds are not written as exact eval annotations. PGN game moves are checked for legality; illegal moves, UCI crashes, missing commits or build failures are reported as errors, never silently scored. Cancellation retains completed games/artifacts. After a service restart, an in-progress job is marked interrupted; queued jobs remain queued. A partial game does not become a draw.

## JSON API

Base path is **relative to the dashboard mount**, e.g. `https://host/storm-lab/api/v1`. Every API call requires `Authorization: Bearer <token>`; only the static shell, assets and `/healthz` are unauthenticated. Never put the token in a URL. Responses are JSON except artifact downloads. The client does not forward authorization to a redirected host.

| Request | Result |
| --- | --- |
| GET /api/v1/schema | OpenAPI 3 contract |
| GET /api/v1/pulls | Open PR metadata, eligibility/reason, observed head SHA and GitHub comment configuration |
| GET /api/v1/suites | IDs, names, descriptions, available pairs and source hashes |
| POST /api/v1/jobs | Queue a job; 201 with id and resolved state when available |
| GET /api/v1/jobs | Latest-first job summaries |
| GET /api/v1/jobs/{id} | Status, config, SHA/build metadata, progress, results and available artifacts |
| POST /api/v1/jobs/{id}/cancel | Send `{}` with JSON content type. Queued cancellation is immediate; active work stops at a safe boundary |
| GET /api/v1/jobs/{id}/artifacts/{name} | `matches.pgn`, `results.json`, or `build.log` when present |

Commit-mode example request body:
```json
{"candidate":"48213ea5","suite":"standard","times_ms":[100,500,1000],"pairs":4,"seed":42,"max_plies":240}
```
PR-mode example (replace the illustrative head SHA with the exact 40-hex value from `GET /api/v1/pulls`; never send both the `candidate` and PR fields):
```json
{"pr_number":7,"expected_head_sha":"0123456789012345678901234567890123456789","suite":"standard","times_ms":[100,500,1000],"pairs":4,"seed":42,"max_plies":240}
```
PR jobs expose the recorded `pr` metadata and `comments.start` / `comments.final` delivery state, attempts, comment IDs and any delivery errors. A rejected stale selection uses HTTP 409. The API bearer still authenticates the caller; never submit a GitHub token in a request.

Python CLI (stdlib only, no third-party libraries; also installed at `/opt/storm-lab/tools/stormlab.py` on the VM). An HTTP `.ts.net` hostname is accepted only when its resolved addresses are exclusively Tailscale IPs, and the client pins the connection to a validated address while preserving the HTTP Host header:
```sh
export STORM_LAB_URL=https://host/storm-lab/
export STORM_LAB_TOKEN_FILE=/path/to/your/private-token
python3 tools/stormlab.py suites
python3 tools/stormlab.py run 48213ea5 --suite imbalanced --pairs 2 --times 100 500 1000 --wait
python3 tools/stormlab.py pulls
# Replace example head SHA with the exact value from pulls.
python3 tools/stormlab.py run --pr 7 --expected-head-sha 0123456789012345678901234567890123456789 --pairs 4 --wait
python3 tools/stormlab.py list
python3 tools/stormlab.py show <job-id>
python3 tools/stormlab.py cancel <job-id>
python3 tools/stormlab.py download <job-id> matches.pgn storm-games.pgn
```
`--wait`/watch prints progress to stderr and final JSON to stdout; nonzero exit on unsuccessful job. Job states: queued → building → running → completed, failed, cancelled or interrupted. Cancellation may temporarily be cancelling. Errors use `{"error":"…"}`; 400 invalid, 401 unauthenticated, 404 missing, 409 stale/ineligible PR, 415 not JSON, 429 queue full, 503 PR comments not configured/service unavailable, 507 insufficient storage/retention.

## Operations and boundaries

Python 3.9+, git, GNU g++, bubblewrap and libseccomp are required. No pip install at runtime; pinned python-chess and spdlog are bundled with license notices. One job runs serially, plus at most three waiting. No simultaneous builds/engine searches. One engine may remain idle in memory while the other moves. The systemd unit uses a dedicated nonroot account, low scheduling priority and CPU weight, resource limits and read-only application files; it does not impose an artificial CPU quota or touch existing VM services. Expect slower experiments under load. Treat code from the fixed repo as trusted, not a general hostile-code execution service. Build and engine processes run in a filesystem/PID sandbox; credentials and data aren't mounted, and sockets/io_uring are denied by syscall filter. There is no fallback that runs unisolated engines.

The service defaults to 127.0.0.1:8788. Never put an unauthenticated code-execution service on a public interface. Use an SSH tunnel, Tailscale or the documented HTTPS proxy; if exposing the authenticated UI more broadly, restrict network access at the proxy where feasible. Keep the token private and rotate it by replacing the protected token file then restarting the dedicated service; do not print it to logs or paste it into a URL. The optional GitHub fine-grained personal access token is separate from that Lab bearer: restrict it to `Totomosic/Storm`, grant Pull requests read/write, and store it at `/etc/storm-lab/github-token` as `root:storm-lab`, mode `0440`. See [deployment instructions](deploy/README.md#github-pr-comment-credential) for secure setup and rotation. Never paste credentials into chat, commands, logs or URLs. Limits: up to 32 pairs (also limited to book size), 1–6 distinct integer controls (100–1000 ms), 40–400 extra plies/game and 24 h estimated total move time/job, 400 stored jobs and 1 GiB free-space floor at submission. Monitor storage (Git mirror, build cache, logs, PGNs). To fully archive/reset history, **stop Storm Lab**, back up its entire data directory, and provision a fresh one owned by the service user. Do not edit a live SQLite/WAL or remove an in-use binary. This is an operator action, not an automated cleanup of user history.

## Tests

```sh
python3 -m unittest discover -s tests -v
# Optional UI Chromium test (development dependencies: Playwright and Chromium)
python3 tests/test_dashboard.py
```

Merge advice applies only to the unchanged PR head and actual target: the target must still be the tested codex baseline, and Git must confirm that the tested head contains that baseline. A diverged PR may still be measured, but must be updated and retested before its result supports merging.
