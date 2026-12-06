#!/usr/bin/env python3
"""Unit and integration tests for exact-Q KKT co-state repair budgeting coupled with Issue #12.

Pure stdlib unittest (pytest-compatible), zero bare asserts, 3x -I / -O -B -W error clean.
"""
from __future__ import annotations

from fractions import Fraction
from pathlib import Path
import sys
import tempfile
import unittest

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from mcproof.repair_loop import (  # noqa: E402
    allocate_kkt_repair_budgets,
    evaluate_kkt_harvest_deadband,
    run_repair_split,
)


class TestKKTRepairBudgetIssue12(unittest.TestCase):
    def test_exact_16_item_kkt_gain_61_over_28_and_zero_swaps(self) -> None:
        item_ids = [f"item-{i:02d}" for i in range(16)]
        sens = [64, 64, 48, 48, 32, 32, 16, 16, 4, 4, 2, 2, 1, 1, 1, 1]
        sens_map = dict(zip(item_ids, sens))

        res = allocate_kkt_repair_budgets(
            item_ids,
            sensitivities_by_id=sens_map,
            total_turns=16,
            min_turns=0,
            max_turns=4,
        )
        self.assertTrue(res["kkt_threshold_holds"])
        self.assertEqual(res["improving_swaps"], 0)
        self.assertEqual(sum(res["turns_by_id"].values()), 16)
        self.assertEqual(res["gain_ratio_vs_uniform_frac"], "61/28")

        # Homogeneous null -> exact 1/1
        hom_map = {iid: 1 for iid in item_ids}
        hom = allocate_kkt_repair_budgets(
            item_ids,
            sensitivities_by_id=hom_map,
            total_turns=16,
            min_turns=0,
            max_turns=4,
        )
        self.assertEqual(hom["gain_ratio_vs_uniform_frac"], "1/1")
        self.assertEqual(hom["improving_swaps"], 0)

    def test_harvest_deadband_exact_zero_inside_spread(self) -> None:
        blocked = evaluate_kkt_harvest_deadband(
            eta=Fraction(4, 5),
            deploy_marginal=Fraction(5, 1),
            harvest_marginal=Fraction(4, 1),
        )
        self.assertFalse(blocked["transfer_allowed"])
        self.assertEqual(blocked["net_gain_frac"], "0/1")

        active = evaluate_kkt_harvest_deadband(
            eta=Fraction(4, 5),
            deploy_marginal=Fraction(10, 1),
            harvest_marginal=Fraction(6, 1),
        )
        self.assertTrue(active["transfer_allowed"])
        self.assertEqual(active["net_gain_frac"], "2/1")

    def test_issue12_prior_gap_summary_concentrates_turns_and_beats_uniform(self) -> None:
        # Prior public-split oracle-grader gap mirroring Issue #12 bare-model receipts:
        # A: 0/1 (eligible), B: 4/9 (ineligible), C: 11/11 (ineligible), D: 0/2 (eligible).
        prior_gap = {
            "oracle_version": "mcproof-inference-oracle/v0.2",
            "by_family": {
                "A": {"items": 12, "oracle_passes": 1, "grader_rejects_among_oracle_passes": 0},
                "B": {"items": 12, "oracle_passes": 9, "grader_rejects_among_oracle_passes": 4},
                "C": {"items": 12, "oracle_passes": 11, "grader_rejects_among_oracle_passes": 11},
                "D": {"items": 12, "oracle_passes": 2, "grader_rejects_among_oracle_passes": 0},
            },
        }
        items = [
            {"id": "a1", "family": "A", "prompt": "P-A1"},
            {"id": "d1", "family": "D", "prompt": "P-D1"},
            {"id": "b1", "family": "B", "prompt": "P-B1"},
            {"id": "c1", "family": "C", "prompt": "P-C1"},
        ]

        # Synthetic deterministic generator + oracle + grader:
        # - A and D pass on turn 1 under both oracle (VERIFIED) and grader.
        # - B and C suffer a subtier false oracle pass on turn 1 (Issue #12), then achieve
        #   a genuine VERIFIED pass on turn 3.
        def gen(_prompt: str, turn_idx: int) -> dict[str, object]:
            return {
                "content": f"candidate-turn-{turn_idx}",
                "prompt_tokens": 10,
                "completion_tokens": 5,
            }

        def inf_oracle(item: dict[str, object], text: str) -> dict[str, object]:
            fam = item["family"]
            if fam in ("A", "D") or text == "candidate-turn-3":
                return {"passed": True, "findings": [], "epistemic_status": "VERIFIED"}
            return {"passed": True, "findings": [], "epistemic_status": "UNVERIFIED_SUBTIER"}

        def eval_grader(item: dict[str, object], text: str) -> dict[str, object]:
            fam = item["family"]
            if fam in ("A", "D"):
                return {"passed": True, "findings": []}
            return {"passed": text == "candidate-turn-3", "findings": []}

        # Uniform budget: 2 turns each (total_turns = 8) -> B and C stop before turn 3 (2/4 pass).
        unif_rep = run_repair_split(
            items,
            gen,
            max_turns=2,
            inference_oracle_fn=inf_oracle,
            eval_grader_fn=eval_grader,
            include_plane1_retrieval=False,
            prior_gap_summary=prior_gap,
        )
        self.assertEqual(unif_rep["pass_curve"]["k=2"]["passed"], 2)

        # KKT adaptive budget at the EXACT SAME total_turns=8 (min=1, max=4):
        # Concentrates extra turns onto highest-gap family C (w=2 -> 4 turns) & B (w=13/9 -> 2 turns)
        # while keeping eligible A/D at 1 turn -> strictly beats uniform (3/4 > 2/4 at 8 turns).
        kkt_rep8 = run_repair_split(
            items,
            gen,
            max_turns=4,
            inference_oracle_fn=inf_oracle,
            eval_grader_fn=eval_grader,
            include_plane1_retrieval=False,
            prior_gap_summary=prior_gap,
            use_kkt_turn_budget=True,
            kkt_total_turns=8,
            kkt_min_turns=1,
        )
        alloc8 = kkt_rep8["kkt_budget_allocation"]
        self.assertTrue(alloc8["kkt_threshold_holds"])
        self.assertEqual(alloc8["improving_swaps"], 0)
        self.assertEqual(alloc8["early_stop_disabled_families"], ["B", "C"])
        self.assertEqual(alloc8["turns_by_id"], {"a1": 1, "d1": 1, "b1": 2, "c1": 4})
        self.assertEqual(kkt_rep8["pass_curve"]["k=4"]["passed"], 3)
        self.assertEqual(kkt_rep8["budget_totals"]["replies_used"], 8)

        # With 1 additional turn (total_turns=9), KKT routes it to B (b1=3) -> 4/4 pass.
        kkt_rep9 = run_repair_split(
            items,
            gen,
            max_turns=4,
            inference_oracle_fn=inf_oracle,
            eval_grader_fn=eval_grader,
            include_plane1_retrieval=False,
            prior_gap_summary=prior_gap,
            use_kkt_turn_budget=True,
            kkt_total_turns=9,
            kkt_min_turns=1,
        )
        self.assertEqual(kkt_rep9["kkt_budget_allocation"]["turns_by_id"], {"a1": 1, "d1": 1, "b1": 3, "c1": 4})
        self.assertEqual(kkt_rep9["pass_curve"]["k=4"]["passed"], 4)

    def test_checkpoint_invalidated_when_kkt_budget_changes(self) -> None:
        items = [{"id": "c1", "family": "C", "prompt": "P-C1"}]

        def gen(_prompt: str, turn_idx: int) -> dict[str, object]:
            return {"content": f"cand-{turn_idx}", "prompt_tokens": 4, "completion_tokens": 2}

        def inf_oracle(_item: dict[str, object], _text: str) -> dict[str, object]:
            return {"passed": False, "findings": [{"code": "ERR", "message": "retry"}]}

        def eval_grader(_item: dict[str, object], text: str) -> dict[str, object]:
            return {"passed": text == "cand-3", "findings": []}

        with tempfile.TemporaryDirectory() as td:
            ckpt = Path(td) / "ckpt.jsonl"
            r1 = run_repair_split(
                items,
                gen,
                max_turns=4,
                inference_oracle_fn=inf_oracle,
                eval_grader_fn=eval_grader,
                include_plane1_retrieval=False,
                checkpoint_jsonl=ckpt,
                turn_budgets_by_id={"c1": 2},
            )
            self.assertEqual(r1["pass_curve"]["k=4"]["passed"], 0)
            self.assertEqual(r1["items"][0]["turns_used"], 2)

            r2 = run_repair_split(
                items,
                gen,
                max_turns=4,
                inference_oracle_fn=inf_oracle,
                eval_grader_fn=eval_grader,
                include_plane1_retrieval=False,
                checkpoint_jsonl=ckpt,
                turn_budgets_by_id={"c1": 3},
            )
            self.assertEqual(r2["pass_curve"]["k=4"]["passed"], 1)
            self.assertEqual(r2["items"][0]["turns_used"], 3)

    def test_fail_closed_validation_controls(self) -> None:
        with self.assertRaises(ValueError):
            allocate_kkt_repair_budgets([], total_turns=0)
        with self.assertRaises(ValueError):
            allocate_kkt_repair_budgets(["x", "x"], total_turns=2)
        with self.assertRaises(ValueError):
            allocate_kkt_repair_budgets(
                ["x"],
                total_turns=2,
                min_turns=0,
                max_turns=2,
                tier_multipliers=(Fraction(1, 2), Fraction(1, 1)),
            )
        with self.assertRaises(ValueError):
            allocate_kkt_repair_budgets(
                ["x"],
                total_turns=1,
                sensitivities_by_id={"x": True},  # type: ignore[dict-item]
            )
        with self.assertRaises(ValueError):
            allocate_kkt_repair_budgets(
                ["x"],
                total_turns=1,
                sensitivities_by_id={"x": 1.5},  # type: ignore[dict-item]
            )
        with self.assertRaises(ValueError):
            evaluate_kkt_harvest_deadband(
                eta=Fraction(0, 1),
                deploy_marginal=Fraction(5, 1),
                harvest_marginal=Fraction(1, 1),
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
