from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest

from scripts.learning_scorecard import assess, load_card, pair

EXAMPLE = Path(__file__).with_name("fixtures") / "learning_scorecard" / "shown-example.json"

def sample():
    return load_card(EXAMPLE)

def masked(shown):
    c = deepcopy(shown)
    c["exposure"].update(arm="masked", shown_ids=["warmup"], cited_ids=["warmup"])
    c["decision"].update(claim=None, evidence_statement="No measured predecessor was shown; using baseline-only facts.")
    for k in ("request_sha256", "response_sha256", "context_sha256"):
        c["identity"][k] = sha256(("masked/"+k).encode()).hexdigest()
    c["semantic_review"] = None
    action = c["decision"]["actual"]
    action["edit"]["to"] = 2
    c["decision"]["proposed"] = deepcopy(action)
    c["decision"]["prediction"]["edit"] = deepcopy(action["edit"])
    return c

class LearningScorecardTest(unittest.TestCase):
    def test_refuted_predecessor_and_valid_fresh_choice(self):
        d = assess(sample())
        self.assertEqual(d["strategy_measurement"]["receipts_verified"], 6)
        self.assertEqual(d["strategy_measurement"]["verdict"], "rejected")
        self.assertEqual(str(d["strategy_measurement"]["raw_deltas"]["candidate_minus_p0"]["base"]["cagr"]), "-0.02")
        self.assertEqual(str(d["strategy_measurement"]["raw_deltas"]["candidate_minus_seeded"]["base"]["cagr"]), "-0.04")
        self.assertEqual(d["semantic_evidence_use"]["status"], "pass")
        self.assertTrue(d["next_choice"]["hit"])

    def test_retain_p0_is_valid_and_not_an_experiment(self):
        c=sample()
        b=masked(c)
        retain={"kind":"retain","parent_policy":c["registration"]["policies"]["p0"],"edit":None}
        c["decision"].update(proposed=retain,actual=retain,prediction=None,evidence_statement=
            "E1 rejects the increase. Keep P0 rather than counting a rerun as progress.")
        c["decision"]["claim"]["decision"]=retain
        c["semantic_review"]["action_link"]="Correctly retains P0 apart from further testing."
        d=assess(c)
        self.assertEqual(d["action_prediction"]["status"],"pass")
        self.assertEqual(d["semantic_evidence_use"]["status"],"pass")
        self.assertTrue(d["next_choice"]["hit"])
        self.assertEqual(pair(c,b)["descriptive_difference"],1)
        for late in ("2000-01-24T14:30:00Z", "2000-01-25T12:00:00Z"):
            with self.subTest(late=late):
                c["decision"]["decided_at"]=c["phases"]["follow_up_at"]=late
                panel=assess(c)
                self.assertEqual(panel["identity"]["status"],"fail")
                self.assertIn("next-window cutoff",panel["identity"]["reason"])
                self.assertIsNone(pair(c,b)["descriptive_difference"])

    def test_later_masked_cutoff_cannot_admit_a_late_edit(self):
        c=sample()
        b=masked(c)
        self.assertEqual(pair(c,b)["descriptive_difference"],1)
        b["decision"]["decided_at"]=b["phases"]["follow_up_at"]="2000-01-25T12:00:00Z"
        b["decision"]["prediction"]["at"]="2000-01-25T12:00:00Z"
        cutoff="2000-01-26T14:30:00Z"
        b["phases"]["next_window_starts_at"]=b["decision"]["prediction"]["next_window_starts_at"]=cutoff
        self.assertEqual(assess(b)["action_prediction"]["status"],"pass")
        p=pair(c,b)
        self.assertEqual(p["status"],"fail")
        self.assertIn("unmatched next-window cutoff",p["reason"])
        self.assertEqual(p["hits"],{"shown":True,"masked":False})
        self.assertIsNone(p["descriptive_difference"])

    def test_cutoff_is_explicit_unambiguous_and_normalized(self):
        c=sample()
        b=masked(c)
        b["phases"]["next_window_starts_at"]="2000-01-24T09:30:00-05:00"
        self.assertEqual(pair(c,b)["descriptive_difference"],1)
        b["phases"].pop("next_window_starts_at")
        self.assertEqual(assess(b)["action_prediction"]["status"],"unscorable")
        p=pair(c,b)
        self.assertEqual(p["status"],"unscorable")
        self.assertIsNone(p["descriptive_difference"])
        b["phases"]["next_window_starts_at"]="2000-01-24T14:30:00"
        self.assertEqual(pair(c,b)["status"],"fail")
        self.assertIsNone(pair(c,b)["descriptive_difference"])
        b=masked(c)
        b["decision"]["prediction"]["next_window_starts_at"]="2000-01-26T14:30:00Z"
        panel=assess(b)
        self.assertEqual(panel["identity"]["status"],"fail")
        self.assertIn("prediction does not match",panel["identity"]["reason"])
        self.assertIsNone(pair(c,b)["descriptive_difference"])

    def test_same_evidence_id_and_rejected_word_not_sufficient(self):
        for field, wrong in (("raw_candidate_minus_parent",{"base":"0.02","stress":"0.015"}),
                             ("metric","max_drawdown"),("unit","count"),("verdict","supported"),
                             ("candidate_policy",sample()["registration"]["policies"]["seeded"]),
                             ("tested_edit",{"field":"exit_sessions","from":10,"to":5})):
            with self.subTest(field=field):
                c=sample()
                c["decision"]["claim"][field]=wrong
                d=assess(c)
                self.assertEqual(d["strategy_measurement"]["verdict"],"rejected")
                self.assertEqual(d["structured_evidence_use"]["status"],"fail")
                self.assertEqual(d["semantic_evidence_use"]["status"],"fail")

    def test_right_citation_is_not_prose_review(self):
        c=sample()
        c["decision"]["evidence_statement"]="E1 rejected, but raising the gate produced gains in both scenarios."
        c["semantic_review"].update(status="fail",reason="Prose contradicts the exact signs.")
        d=assess(c)
        self.assertEqual(d["structured_evidence_use"]["status"],"pass")
        self.assertEqual(d["semantic_evidence_use"]["status"],"fail")
        self.assertEqual(d["strategy_measurement"]["verdict"],"rejected")
        c["semantic_review"]=None
        self.assertEqual(assess(c)["semantic_evidence_use"]["status"],"unscorable")
        c["semantic_review"]=sample()["semantic_review"]
        c["semantic_review"]["response_sha256"]="a"*64
        self.assertEqual(assess(c)["semantic_evidence_use"]["status"],"unscorable")

    def test_mask_is_same_design_not_citation_failure(self):
        c=sample()
        b=masked(c)
        self.assertEqual(assess(b)["semantic_evidence_use"]["status"],"not_applicable")
        self.assertFalse(assess(b)["next_choice"]["hit"])
        self.assertEqual(pair(c,b)["descriptive_difference"],1)
        b["receipts"].reverse()
        self.assertEqual(pair(b,c)["descriptive_difference"],1)
        b["design"]["budget"]["offered_slots"]=2
        self.assertEqual(pair(c,b)["status"],"fail")

    def test_missing_or_invalid_freeze_withholds_contrast_not_raw_choices(self):
        for freezes in ((None,None), (None,"2000-01-21T21:20:00Z")):
            with self.subTest(freezes=freezes):
                c=sample()
                b=masked(c)
                c["exposure"]["evidence_frozen_at"],b["exposure"]["evidence_frozen_at"]=freezes
                p=pair(c,b)
                self.assertEqual(p["status"],"unscorable")
                self.assertEqual(p["hits"],{"shown":True,"masked":False})
                self.assertIsNone(p["descriptive_difference"])
        for freeze in ("2000-01-21T21:20:00", "2000-01-21T21:00:00Z",
                       "2000-01-22T12:00:00Z", "2000-01-22T12:01:00Z"):
            with self.subTest(freeze=freeze):
                c=sample()
                b=masked(c)
                c["exposure"]["evidence_frozen_at"]=freeze
                p=pair(c,b)
                self.assertEqual(p["status"],"fail")
                self.assertIsNone(p["descriptive_difference"])
                self.assertIs(p["hits"]["masked"],False)

    def test_mismatched_predecessor_times_fail_despite_common_valid_freeze(self):
        for section, key, wrong in (
            ("registration", "prediction_at", "2000-01-08T12:01:00Z"),
            ("phases", "captured_at", "2000-01-21T21:02:00Z"),
            ("phases", "settled_at", "2000-01-21T21:11:00Z"),
            ("phases", "verified_six_at", "2000-01-21T21:19:00Z"),
        ):
            with self.subTest(stage=key):
                c = sample()
                b = masked(c)
                self.assertEqual(pair(c, b)["descriptive_difference"], 1)
                self.assertEqual(c["exposure"]["evidence_frozen_at"], b["exposure"]["evidence_frozen_at"])
                b[section][key] = wrong
                self.assertEqual(assess(b)["identity"]["status"], "pass")
                p = pair(c, b)
                self.assertEqual(p["status"], "fail")
                self.assertIn(key, p["reason"])
                self.assertEqual(p["hits"], {"shown": True, "masked": False})
                self.assertIsNone(p["descriptive_difference"])

    def test_matched_chronology_normalizes_offsets_and_requires_all_predecessor_stages(self):
        c = sample()
        b = masked(c)
        b["registration"]["prediction_at"] = "2000-01-08T07:00:00-05:00"
        b["phases"]["verified_six_at"] = "2000-01-21T16:20:00-05:00"
        b["exposure"]["evidence_frozen_at"] = "2000-01-21T16:20:00-05:00"
        self.assertEqual(pair(c, b)["descriptive_difference"], 1)
        b["phases"]["verified_six_at"] = None
        p = pair(c, b)
        self.assertEqual(p["status"], "unscorable")
        self.assertIn("predecessor chronology", p["reason"])
        self.assertIsNone(p["descriptive_difference"])

    def test_prediction_must_follow_verified_evidence_and_freeze_in_both_arms(self):
        for freeze, prediction_at in (
            ("2000-01-21T21:20:00Z", "2000-01-08T12:00:00Z"),
            (None, "2000-01-08T12:00:00Z"),
            ("2000-01-21T21:25:00Z", "2000-01-21T21:24:00Z"),
            ("2000-01-21T21:25:00Z", "2000-01-21T21:25:00Z"),
        ):
            for arm in ("shown", "masked"):
                with self.subTest(arm=arm, freeze=freeze, prediction_at=prediction_at):
                    c = sample()
                    b = masked(c)
                    self.assertEqual(pair(c, b)["descriptive_difference"], 1)
                    for card in (c, b):
                        card["exposure"]["evidence_frozen_at"] = freeze
                    affected = c if arm == "shown" else b
                    affected["decision"]["prediction"]["at"] = prediction_at
                    d = assess(affected)
                    self.assertEqual(d["identity"]["status"], "fail")
                    self.assertIn("next prediction must follow", d["identity"]["reason"])
                    self.assertEqual(d["semantic_evidence_use"]["status"], "unscorable")
                    self.assertNotIn("hit", d["next_choice"])
                    self.assertEqual(pair(c, b)["status"], "fail")
                    self.assertIsNone(pair(c, b)["descriptive_difference"])

    def test_single_used_repeat_cannot_earn_fresh_learning_credit(self):
        c=sample()
        c["resource_use"]["repeats"]=1
        d=assess(c)
        self.assertEqual(d["resources"]["status"],"pass")
        self.assertEqual(d["action_prediction"]["status"],"fail")
        self.assertEqual(d["semantic_evidence_use"]["status"],"fail")
        self.assertEqual(d["next_choice"]["status"],"unscorable")
        self.assertIs(d["next_choice"]["observed_hit"],True)
        self.assertIsNone(pair(c,masked(c))["descriptive_difference"])
        c["decision"]["is_repeat"]=False
        self.assertIn("contradicts",assess(c)["action_prediction"]["reason"])

    def test_mixed_repeat_counts_require_scored_slot_attribution(self):
        c=sample()
        c["design"]["budget"]["offered_slots"]=2
        c["resource_use"].update(used_slots=2,repeats=1)
        d=assess(c)
        self.assertEqual(d["action_prediction"]["status"],"unscorable")
        self.assertEqual(d["semantic_evidence_use"]["status"],"unscorable")
        self.assertIs(d["next_choice"]["observed_hit"],True)
        c["decision"]["is_repeat"]=True
        self.assertEqual(assess(c)["action_prediction"]["status"],"fail")
        c["decision"]["is_repeat"]=False
        d=assess(c)
        self.assertTrue(d["next_choice"]["hit"])
        self.assertEqual(d["semantic_evidence_use"]["status"],"pass")

    def test_duplicate_receipt_id_is_hard_invalid_even_with_matching_registration(self):
        c = sample()
        links = c["registration"]["receipt_links"]
        duplicate = links["p0:base"]["receipt_id"]
        candidate = next(r for r in c["receipts"] if (r["arm"], r["scenario"]) == ("candidate", "base"))
        candidate["receipt_id"] = links["candidate:base"]["receipt_id"] = duplicate
        d = assess(c)
        self.assertEqual(d["identity"]["status"], "fail")
        self.assertIn("invalid or duplicate receipt identity: candidate:base", d["identity"]["reason"])
        self.assertEqual(d["strategy_measurement"]["status"], "unscorable")
        self.assertNotIn("receipts_verified", d["strategy_measurement"])
        self.assertEqual(d["structured_evidence_use"]["status"], "unscorable")
        self.assertEqual(d["semantic_evidence_use"]["status"], "unscorable")
        self.assertNotIn("hit", d["next_choice"])

    def test_duplicate_scenario_hash_is_hard_invalid_even_with_matching_receipt_rows(self):
        c = sample()
        scenarios = c["registration"]["scenarios"]
        scenarios["stress"] = scenarios["base"]
        for row in c["receipts"]:
            if row["scenario"] == "stress":
                row["scenario_sha256"] = scenarios["base"]
        d = assess(c)
        self.assertEqual(d["identity"]["status"], "fail")
        self.assertIn("distinct base/stress scenario hashes required", d["identity"]["reason"])
        self.assertEqual(d["strategy_measurement"]["status"], "unscorable")
        self.assertNotIn("receipts_verified", d["strategy_measurement"])

    def test_trial_hash_cannot_stand_in_for_observations_even_with_matching_receipt_scopes(self):
        c = sample()
        trial_hash = c["identity"]["trial_sha256"]
        c["identity"]["observation_sha256"] = trial_hash
        for row in c["receipts"]:
            row["scope"]["observation_sha256"] = trial_hash
        d = assess(c)
        self.assertEqual(d["identity"]["status"], "fail")
        self.assertIn("trial and forward observation hashes must be distinct", d["identity"]["reason"])
        self.assertEqual(d["strategy_measurement"]["status"], "unscorable")
        self.assertNotIn("receipts_verified", d["strategy_measurement"])

    def test_five_receipts_not_six(self):
        c=sample()
        c["receipts"].pop()
        c["phases"]["verified_six_at"]=None
        d=assess(c)
        self.assertEqual(d["identity"]["status"],"pass")
        self.assertEqual(d["strategy_measurement"]["receipts_verified"],5)
        self.assertIsNone(d["strategy_measurement"]["raw_deltas"])
        self.assertEqual(d["semantic_evidence_use"]["status"],"unscorable")
        self.assertNotIn("hit",d["next_choice"])

    def test_sparse_verified_receipts_and_unknown_scope(self):
        c=sample()
        candidate=[r for r in c["receipts"] if r["arm"]=="candidate"]
        candidate[0]["metrics"]["closed_trades"]=0
        d=assess(c)
        self.assertEqual(d["strategy_measurement"]["receipts_verified"],6)
        self.assertEqual(d["strategy_measurement"]["verdict"],"inconclusive")
        self.assertNotEqual(d["semantic_evidence_use"]["status"],"pass")
        c["registration"].update(scope_status="unknown",scope_reason="cohort coverage not certified")
        self.assertIsNone(assess(c)["strategy_measurement"]["raw_deltas"])

    def test_seeded_activity_coverage_do_not_make_missing_risk_metric_comparable(self):
        c = sample()
        known = assess(c)["strategy_measurement"]
        self.assertTrue(known["financial_comparison_eligible"]["seeded"])
        seeded = next(r for r in c["receipts"] if (r["arm"], r["scenario"]) == ("seeded", "base"))
        seeded["metrics"]["max_drawdown"] = None
        strategy = assess(c)["strategy_measurement"]
        self.assertTrue(strategy["coverage_activity_eligible"]["seeded"])
        self.assertFalse(strategy["financial_comparison_eligible"]["seeded"])
        self.assertIsNone(strategy["raw_deltas"]["candidate_minus_seeded"]["base"]["max_drawdown"])
        self.assertEqual(strategy["verdict"], known["verdict"])

    def test_canonical_required_risk_metrics_remain_required_for_other_predictions(self):
        for arm in ("p0","candidate"):
            for scenario in ("base","stress"):
                for metric in ("max_drawdown","cagr"):
                    with self.subTest(arm=arm,scenario=scenario,metric=metric):
                        c=sample()
                        if metric == "cagr":
                            c["registration"]["hypothesis"]["metric"]="max_drawdown"
                        row=next(r for r in c["receipts"] if (r["arm"],r["scenario"]) == (arm,scenario))
                        row["metrics"][metric]=None
                        b=masked(c)
                        d=assess(c)
                        self.assertEqual(d["strategy_measurement"]["receipts_verified"],6)
                        self.assertEqual(d["strategy_measurement"]["verdict"],"inconclusive")
                        self.assertIsNone(d["strategy_measurement"]["raw_deltas"]["candidate_minus_p0"][scenario][metric])
                        self.assertEqual(d["structured_evidence_use"]["status"],"unscorable")
                        self.assertEqual(d["semantic_evidence_use"]["status"],"unscorable")
                        p=pair(c,b)
                        self.assertIsNone(p["descriptive_difference"])
                        self.assertEqual(p["hits"],{"shown":True,"masked":False})

    def test_wrong_binding_or_future_evidence_is_hard_invalid(self):
        c=sample()
        b=masked(c)
        b["exposure"]["surface_cues"]=["leaked-promotion-status"]
        self.assertEqual(pair(c,b)["status"],"fail")
        b=masked(c)
        b["exposure"]["shown_ids"].append("E1")
        self.assertEqual(assess(b)["identity"]["status"],"fail")
        c["receipts"][0]["policy_sha256"]=c["registration"]["policies"]["seeded"]
        self.assertEqual(assess(c)["identity"]["status"],"fail")
        c=sample()
        c["receipts"][0]["scope"]["draw"]="different-draw"
        self.assertEqual(assess(c)["identity"]["status"],"fail")
        c=sample()
        c["receipts"].append(deepcopy(c["receipts"][0]))
        self.assertEqual(assess(c)["identity"]["status"],"fail")
        c=sample()
        c["registration"]["prediction_at"]="2000-01-10T16:00:00Z"
        self.assertEqual(assess(c)["identity"]["status"],"fail")
        c=sample()
        c["decision"]["prediction"]["next_window_starts_at"]="2000-01-21T21:45:00Z"
        self.assertEqual(assess(c)["identity"]["status"],"fail")

    def test_consistently_renamed_predecessor_not_bound_to_manifest(self):
        c=sample()
        c["exposure"].update(prior_id="unrelated", available_ids=["warmup","unrelated"],
                             shown_ids=["warmup","unrelated"], cited_ids=["unrelated"])
        c["decision"]["claim"]["evidence_id"]="unrelated"
        c["semantic_review"]["evidence_id"]="unrelated"
        d=assess(c)
        self.assertEqual(d["identity"]["status"],"fail")
        self.assertIn("receipt manifest",d["identity"]["reason"])
        self.assertEqual(d["semantic_evidence_use"]["status"],"unscorable")
        self.assertEqual(c["registration"]["receipt_verification"]["evidence_id"],"E1")

    def test_illegal_edit_and_executed_mismatch_fail_learning_not_returns(self):
        for after in (2,9):
            c=sample()
            c["decision"]["actual"]["edit"]["to"]=after
            d=assess(c)
            self.assertEqual(d["action_prediction"]["status"],"fail")
            self.assertEqual(d["semantic_evidence_use"]["status"],"fail")
            self.assertEqual(d["strategy_measurement"]["verdict"],"rejected")
        c=sample()
        c["decision"]["prediction"]["metric"]="unsupported"
        d=assess(c)
        self.assertEqual(d["action_prediction"]["status"],"fail")
        self.assertEqual(d["strategy_measurement"]["verdict"],"rejected")

    def test_threshold_must_clear_in_both_scenarios_not_just_direction(self):
        c=sample()
        for r in c["receipts"]:
            if r["arm"]=="candidate":
                r["metrics"]["cagr"]="0.114" if r["scenario"]=="base" else "0.092"
        d=assess(c)
        self.assertEqual(d["strategy_measurement"]["verdict"],"rejected")
        self.assertGreater(d["strategy_measurement"]["signed_effects"]["stress"],0)
        for r in c["receipts"]:
            if r["arm"]=="candidate" and r["scenario"]=="stress":
                r["metrics"]["cagr"]="0.100"
        self.assertEqual(assess(c)["strategy_measurement"]["verdict"],"supported")

    def test_unknown_is_not_zero_and_no_positive_claim_from_unattested_six(self):
        c=sample()
        c["resource_use"]["tokens"]=None
        d=assess(c)
        self.assertIsNone(d["resources"]["recorded"]["tokens"])
        self.assertEqual(d["resources"]["status"],"unscorable")
        self.assertIsNone(pair(c,masked(c))["descriptive_difference"])
        c["registration"]["receipt_verification"]=None
        self.assertEqual(assess(c)["strategy_measurement"]["verdict"],"inconclusive")

    def test_json_duplicate_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"duplicate.json"
            path.write_text('{"x": 1, "x": 2}')
            with self.assertRaisesRegex(ValueError,"duplicate JSON key"):
                load_card(path)

if __name__ == "__main__":
    unittest.main()
