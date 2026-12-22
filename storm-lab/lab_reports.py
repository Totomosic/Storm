"""Render bounded, advisory-only Markdown for PR comparison jobs.

Only structured, validated numerical/identity fields enter the report. Never
include engine output, PR titles, user-provided URLs, or arbitrary error text.
"""
import math
import re

_MIN_PAIRS = 20
_STATUS = {"queued", "building", "running", "cancelling", "completed",
           "failed", "cancelled", "interrupted"}


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _int(value, minimum=0):
    return value if type(value) is int and value >= minimum else None


def _number(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def _pct(value):
    number = _number(value)
    return f"{number:.2f}%" if number is not None else "n/a"


def _count(value):
    n = _int(value)
    return str(n) if n is not None else "n/a"


def _nps(value):
    n = _number(value)
    return f"{n:,.0f}" if n is not None and n >= 0 else "n/a"


def _sha(value):
    return value.lower() if isinstance(value, str) and re.fullmatch("[0-9a-fA-F]{40}", value) else None


def _identifier(value):
    return value if isinstance(value, str) and re.fullmatch("[a-f0-9]{32}", value) else "unavailable"


def _revision(job, side):
    m = _mapping(job.get("metadata"))
    return _sha(m.get(side + "_sha")) or _sha(_mapping(m.get(side)).get("sha"))


def _pr_revisions(job):
    pr = _mapping(job.get("pr"))
    return _sha(pr.get("base_sha")), _sha(pr.get("head_sha"))


def _header(job):
    base, head = _pr_revisions(job)
    cfg = _mapping(job.get("config"))
    times = cfg.get("times_ms")
    controls = ", ".join(str(t) for t in times if _int(t, 1) is not None) if isinstance(times, list) else ""
    suite = cfg.get("suite")
    suite = suite if suite in ("standard", "imbalanced") else "unknown"
    return [
        f"- Storm Lab job: `{_identifier(job.get('id'))}`",
        f"- Pull request: #{_count(_mapping(job.get('pr')).get('number'))}",
        f"- Requested base: `{base or 'unavailable'}`",
        f"- Requested head: `{head or 'unavailable'}`",
        f"- Resolved baseline: `{_revision(job, 'baseline') or 'not resolved'}`",
        f"- Resolved candidate: `{_revision(job, 'candidate') or 'not resolved'}`",
        f"- Plan: {suite} suite; {_count(cfg.get('pairs'))} color-swapped pairs per control; "
        f"{controls or 'unknown'} ms/move; cap {_count(cfg.get('max_plies'))} plies; "
        f"seed {_count(cfg.get('seed'))}.",
    ]


def start_report(job):
    """Report the durable job selection, not a prediction of its outcome."""
    return "\n".join(["## Storm Lab comparison started", "", *_header(job), "",
                      "The selected commits are fixed for this comparison. "
                      "Results and an advisory recommendation will follow; no merge is performed."])


def _interval(control):
    value = control.get("paired_ci95_pct")
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        return None
    low, high = map(_number, value)
    if low is None or high is None or not 0 <= low <= high <= 100:
        return None
    return low, high


def _caps(control):
    games = control.get("games")
    if not isinstance(games, list):
        return None
    return sum(_mapping(g).get("termination") == "ply_cap" for g in games)


def _control_row(c):
    ci = _interval(c)
    conf = f"{_pct(ci[0])} to {_pct(ci[1])}" if ci else "n/a"
    change = _number(c.get("nps_change_pct"))
    nps = f"{_nps(c.get('baseline_nps'))} → {_nps(c.get('candidate_nps'))}"
    if change is not None:
        nps += f" ({change:+.2f}%)"
    return ("| " + " | ".join([
        _count(c.get("time_ms")),
        f"{_count(c.get('completed_games'))}/{_count(c.get('planned_games'))}",
        "/".join(_count(c.get(k)) for k in ("wins", "draws", "losses")),
        _count(_caps(c)), _count(c.get("unfinished")), _pct(c.get("score_pct")),
        _pct(c.get("decided_score_pct")), _count(c.get("complete_pairs")),
        _pct(c.get("paired_score_pct")), conf, nps,
    ]) + " |")


def _current_reason(job, current_pr):
    frozen = _mapping(job.get("pr"))
    if not isinstance(current_pr, dict):
        return "Live PR status could not be verified."
    if (_int(frozen.get("number"), 1) is None or
            _int(current_pr.get("number"), 1) != frozen.get("number")):
        return "Live PR identity does not match the tested PR."
    if current_pr.get("state") != "open":
        return "The PR is no longer open."
    if current_pr.get("draft") is not False:
        return "The PR is draft or draft status is unknown."
    if (current_pr.get("supported") is not True or frozen.get("supported") is not True or
            current_pr.get("head_repo") != frozen.get("head_repo") or
            frozen.get("base_ref") != "codex" or current_pr.get("base_ref") != "codex"):
        return "The live PR is not verified as an eligible comparison."
    base, head = _pr_revisions(job)
    if not base or not head or (_sha(current_pr.get("base_sha")) != base or
                                _sha(current_pr.get("head_sha")) != head):
        return "Stale comparison: the current base/head do not match the requested commits."
    if (_revision(job, "baseline"), _revision(job, "candidate")) != (base, head):
        return "The resolved test commits do not match the requested base/head."
    if head == base:
        return "The target and candidate are the same commit; there is no change to merge."
    if _mapping(job.get("metadata")).get("includes_tested_baseline") is not True:
        return "The tested head does not verifiably include the tested codex baseline. Update the PR branch and retest before merging."
    return None


def _evidence_reason(job, controls, results):
    if job.get("status") != "completed" or results.get("status") != "complete":
        return "The job did not complete successfully."
    cfg = _mapping(job.get("config"))
    times, pairs = cfg.get("times_ms"), _int(cfg.get("pairs"), 1)
    if not isinstance(times, list) or not times or any(_int(t, 1) is None for t in times) or pairs is None:
        return "The planned test configuration is missing."
    if (len(controls) != len(times) or
            sorted(c.get("time_ms", -1) if _int(c.get("time_ms"), 1) is not None else -1 for c in controls) != sorted(times)):
        return "Not every planned time control has a result."
    if (results.get("total_games") != 2 * pairs * len(times) or
            results.get("completed_games") != results.get("total_games")):
        return "The planned games were not all played."
    for c in controls:
        if (c.get("planned_games") != 2 * pairs or c.get("completed_games") != 2 * pairs
                or c.get("complete_pairs") != pairs or c.get("unfinished") != 0
                or _caps(c) != 0):
            return "Unfinished/capped games or incomplete color pairs prevent a firm conclusion."
        counts = [_int(c.get(k)) for k in ("wins", "draws", "losses")]
        if (None in counts or sum(counts) != 2 * pairs or
                len(c["games"]) != 2 * pairs):
            return "The W/D/L records are incomplete."
        grouped = {}
        scores = []
        for game in c["games"]:
            if (not isinstance(game, dict) or game.get("candidate_color") not in ("white", "black")
                    or _int(game.get("pair_index")) is None
                    or type(game.get("score")) not in (float, int)
                    or game["score"] not in (0, .5, 1)):
                return "Missing or invalid paired game evidence."
            entry = grouped.setdefault(game["pair_index"], [])
            entry.append(game["candidate_color"])
            scores.append(game["score"])
        if (len(grouped) != pairs or any(sorted(colors) != ["black", "white"] for colors in grouped.values()) or
                [scores.count(1), scores.count(.5), scores.count(0)] != counts):
            return "Paired game evidence does not match the W/D/L records."
        score = (counts[0] + .5 * counts[1]) * 100 / (2 * pairs)
        actual, paired = _number(c.get("score_pct")), _number(c.get("paired_score_pct"))
        interval = _interval(c)
        if (actual is None or paired is None or interval is None or
                not math.isclose(score, actual, abs_tol=1e-6) or
                not math.isclose(score, paired, abs_tol=1e-6) or
                not interval[0] - 1e-6 <= paired <= interval[1] + 1e-6):
            return "Score or paired confidence evidence is unavailable or inconsistent."
    if pairs < _MIN_PAIRS:
        return f"Fewer than {_MIN_PAIRS} distinct complete opening pairs per control; evidence is too small for a firm recommendation."
    if cfg.get("suite") != "standard":
        return "An imbalanced opening suite alone is not evidence of ordinary opening strength."
    benchmark = _mapping(results.get("benchmark"))
    planned = min(8, pairs)
    if (benchmark.get("planned_roots") != planned or benchmark.get("roots") != planned or
            not all((_number(benchmark.get(k)) or 0) > 0 for k in ("baseline_nps", "candidate_nps"))):
        return "Common-root throughput evidence is unavailable or incomplete."
    return None


def _recommend(job, current_pr, controls, results):
    reason = _current_reason(job, current_pr) or _evidence_reason(job, controls, results)
    if reason:
        return "Inconclusive", reason
    intervals = [_interval(c) for c in controls]
    if all(low > 50 for low, _ in intervals):
        return "Merge", "Each planned time control favors the candidate, with its paired 95% bootstrap interval entirely above 50%."
    if all(high < 50 for _, high in intervals):
        return "Do not merge", "Each planned time control favors the baseline, with its paired 95% bootstrap interval entirely below 50%."
    return "Inconclusive", "Paired intervals overlap 50% or disagree across time controls; throughput alone does not establish playing strength."


def final_report(job, current_pr):
    """Show actual comparison evidence and an explicit non-binding decision."""
    status = job.get("status")
    status = status if status in _STATUS else "unknown"
    results = _mapping(job.get("results"))
    controls = results.get("controls")
    controls = [_mapping(c) for c in controls] if isinstance(controls, list) else []
    decision, reason = _recommend(job, current_pr, controls, results)
    lines = ["## Storm Lab comparison result", "", *_header(job), f"- Job status: **{status}**", "",
             f"**Advisory recommendation: {decision}.** {reason}", "",
             "No merge is performed. This is a test advisory, not a substitute for code review or further validation.", "",
             "### Match results (candidate perspective)", "",
             "| ms/move | Played/planned | W/D/L | Ply caps | Unfinished | Score | Decided-only score | Complete pairs | Paired score | Paired 95% CI | Game NPS: base → candidate |",
             "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |"]
    lines += [_control_row(c) for c in controls]
    if not controls:
        lines += ["", "No match results available."]
    lines += ["", "Capped games remain unfinished, not draws. Played counts include unfinished games. "
              "The decided-only score excludes unfinished games and may be biased. "
              "Paired confidence intervals bootstrap complete color-swapped opening pairs; intervals are per control, not a pooled estimate of Elo. "
              "Game NPS is measured from each engine's timed game searches, on positions that may diverge.", "",
              "### Common-root fixed-node benchmark", ""]
    benchmark = _mapping(results.get("benchmark"))
    if not benchmark:
        lines.append("No common-root benchmark available.")
    else:
        lines.append(f"Roots: {_count(benchmark.get('roots'))}/{_count(benchmark.get('planned_roots'))}; "
                     f"nominal node budget per root: {_count(benchmark.get('nodes'))}.")
        lines.append(f"Engine-clock NPS: baseline {_nps(benchmark.get('baseline_nps'))}; "
                     f"candidate {_nps(benchmark.get('candidate_nps'))}; "
                     f"change {_pct(benchmark.get('nps_change_pct'))}.")
    lines.append("Common-root NPS is a separate throughput measurement on the same starting positions; search trees can still differ. It is not an Elo estimate.")
    return "\n".join(lines)
