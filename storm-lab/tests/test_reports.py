import copy
import pathlib
import sys
import unittest
from unittest.mock import patch, Mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lab_reports import final_report, start_report
from lab_matches import summarize_control, benchmark_roots, opening_selection, _empty_metrics


class ReportTest(unittest.TestCase):
    def fixture(self, outcomes=(1, .5), score=75, interval=(60, 90), pairs=24):
        base, head = "a" * 40, "b" * 40
        pr = dict(number=42, title="@everyone malicious title", head_sha=head, base_sha=base,
                  head_repo="Totomosic/Storm", base_ref="codex", state="open", draft=False,
                  supported=True, url="https://example.invalid")
        game_rows = [dict(pair_index=i, candidate_color=color, score=outcome, termination="checkmate")
                     for i in range(pairs) for color, outcome in zip(("white", "black"), outcomes)]
        scores = [g["score"] for g in game_rows]
        c = dict(time_ms=100, planned_games=2*pairs, completed_games=2*pairs,
                 wins=scores.count(1), draws=scores.count(.5), losses=scores.count(0),
                 unfinished=0, complete_pairs=pairs, score_pct=score, decided_score_pct=score,
                 paired_score_pct=score, paired_ci95_pct=list(interval), games=game_rows,
                 baseline_nps=100000, candidate_nps=110000, nps_change_pct=10)
        results = dict(status="complete", total_games=4*pairs, completed_games=4*pairs,
                       controls=[c, dict(copy.deepcopy(c), time_ms=500)],
                       benchmark=dict(roots=8, planned_roots=8, nodes=100000,
                                      baseline_nps=200000, candidate_nps=220000, nps_change_pct=10))
        job = dict(id="c"*32, pr=pr, status="completed",
                   config=dict(times_ms=[100,500], pairs=pairs, suite="standard", seed=42, max_plies=240),
                   metadata=dict(includes_tested_baseline=True, baseline=dict(sha=base), candidate=dict(sha=head)),
                   results=results, error="@everyone malicious log")
        return job, copy.deepcopy(pr)

    def test_merge_and_actual_metrics(self):
        job, live = self.fixture()
        report = final_report(job, live)
        self.assertIn("Advisory recommendation: Merge.", report)
        self.assertIn("24/24/0 | 0 | 0 | 75.00%", report)
        self.assertIn("60.00% to 90.00%", report)
        self.assertIn("100,000 → 110,000 (+10.00%)", report)
        self.assertIn("baseline 200,000; candidate 220,000", report)
        self.assertIn("No merge is performed", report)
        self.assertIn("a"*40, report)
        self.assertIn("b"*40, report)
        self.assertIn("c"*32, report)
        self.assertNotIn("malicious", report)
        self.assertNotIn("https://example.invalid", report)

    def test_do_not_merge(self):
        job, live = self.fixture((0, .5), 25, (10, 40))
        self.assertIn("Advisory recommendation: Do not merge.", final_report(job, live))

    def test_stale_closed_and_draft_never_merge(self):
        job, live = self.fixture()
        for change in (None, dict(head_sha="d"*40), dict(base_sha="d"*40),
                       dict(state="closed"), dict(draft=True), dict(supported=False),
                       dict(head_repo="Other/Storm"), dict(number=43)):
            with self.subTest(change=change):
                current = None if change is None else dict(live, **change)
                self.assertIn("Inconclusive", final_report(job, current))
        job["metadata"]["baseline"]["sha"] = "d"*40
        self.assertIn("Inconclusive", final_report(job, live))

    def test_missing_ancestry_wrong_target_or_identical_commits_not_actionable(self):
        for value in (False, None, "true", 1):
            job, live = self.fixture()
            job["metadata"]["includes_tested_baseline"] = value
            report = final_report(job, live)
            self.assertIn("Inconclusive", report)
            self.assertIn("Update the PR branch and retest", report)
        job, live = self.fixture()
        job["pr"]["base_ref"] = live["base_ref"] = "main"
        self.assertIn("Inconclusive", final_report(job, live))
        job, live = self.fixture()
        job["pr"]["head_sha"] = live["head_sha"] = job["metadata"]["candidate"]["sha"] = live["base_sha"]
        self.assertIn("Inconclusive", final_report(job, live))

    def test_missing_failed_and_cancelled(self):
        job, live = self.fixture()
        for status in ("failed","cancelled","interrupted","running"):
            self.assertIn("Inconclusive", final_report(dict(job,status=status), live))
        self.assertIn("No match results available", final_report(dict(job,results=None), live))

    def test_capped_and_partial(self):
        job, live = self.fixture()
        c = job["results"]["controls"][0]
        c["games"][0].update(score=None, termination="ply_cap")
        c.update(unfinished=1, wins=23, complete_pairs=23, score_pct=None)
        report = final_report(job, live)
        self.assertIn("Inconclusive", report)
        self.assertIn("23/24/0 | 1 | 1 | n/a", report)
        self.assertIn("Capped games remain unfinished, not draws", report)

    def test_tiny_or_overlapping_confidence_is_inconclusive(self):
        job, live = self.fixture(pairs=4)
        self.assertIn("Inconclusive", final_report(job, live))
        job, live = self.fixture(interval=(45, 90))
        self.assertIn("Inconclusive", final_report(job, live))

    def test_incomplete_controls_and_benchmark(self):
        job, live = self.fixture()
        job["results"]["controls"].pop()
        self.assertIn("Inconclusive", final_report(job, live))
        job, live = self.fixture()
        job["results"]["benchmark"] = None
        self.assertIn("Inconclusive", final_report(job, live))

    def test_actual_match_schema_and_nonterminating_decimal_scores(self):
        # Derive all summary metrics/CI via production code, rather than hand-
        # authored fixtures. 21 pairs gives non-terminating decimal percentages.
        pairs = 21
        job, live = self.fixture(pairs=pairs)
        roots, _ = opening_selection(42, pairs)
        games = []
        for i, root in enumerate(roots):
            for color, score in (("white", 1), ("black", .5 if i else 1)):
                games.append(dict(pair_index=i, opening_id=root["id"], candidate_color=color,
                                  termination="checkmate" if score == 1 else "threefold",
                                  score=score, baseline=dict(_empty_metrics(), nodes=20000,
                                      engine_time_ms=100, moves=1, timed_moves=1),
                                  candidate=dict(_empty_metrics(), nodes=22000,
                                      engine_time_ms=100, moves=1, timed_moves=1)))
        job["results"]["controls"] = [summarize_control(t, pairs, games, 42)
                                             for t in (100, 500)]
        base_engine, cand_engine = Mock(), Mock()
        base_engine.analyse.return_value = {"nodes":100000,"time":.5}
        cand_engine.analyse.return_value = {"nodes":100000,"time":.4}
        with patch("lab_matches._open_engine", side_effect=[base_engine,cand_engine]):
            job["results"]["benchmark"] = benchmark_roots(
                "base","candidate",roots,dict(hash_mb=32),lambda:False,lambda *_:None)
        report = final_report(job, live)
        self.assertIn("Merge.", report)
        self.assertIn("76.19%", report)
        self.assertIn("Roots: 8/8", report)
        self.assertIn("baseline 200,000; candidate 250,000", report)

    def test_start_is_safe(self):
        job, _ = self.fixture()
        job["metadata"] = {}
        report = start_report(job)
        self.assertIn("comparison started", report)
        self.assertIn("Requested base: `"+"a"*40, report)
        self.assertIn("Resolved baseline: `not resolved`", report)
        self.assertNotIn("malicious", report)
        self.assertNotIn("https://example.invalid", report)


if __name__ == "__main__":
    unittest.main()
