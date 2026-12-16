import unittest
from datetime import datetime, timedelta, timezone

from vorax.tlang import validate_template
from vorax.weekly_cycle import (
    WEEKLY_CAPABILITY_CURRICULUM,
    WeeklyCycleError,
    aggregate_hunter_reports,
    build_cycle_manifest,
    current_cycle_id,
    prepare_cycle_retry,
    recover_failed_cycle,
    select_weekly_curriculum_task,
    update_hunter_assignment,
    validate_candidate_for_curriculum,
    validate_cycle_id,
    validate_hunter_report,
)


class WeeklyCycleTests(unittest.TestCase):
    def test_cycle_id_uses_iso_week(self):
        self.assertEqual(current_cycle_id(datetime(2026, 11, 21, tzinfo=timezone.utc)), "2026-W47")

    def test_rejects_invalid_cycle_id(self):
        with self.assertRaises(WeeklyCycleError):
            validate_cycle_id("2026-W99")

    def test_curriculum_contains_more_than_20_distinct_tasks(self):
        task_ids = [item["id"] for item in WEEKLY_CAPABILITY_CURRICULUM]
        self.assertGreaterEqual(len(task_ids), 20)
        self.assertEqual(len(task_ids), len(set(task_ids)))

    def test_builds_three_bounded_assignments(self):
        manifest = build_cycle_manifest("2026-W48")
        self.assertEqual(len(manifest["hunter_assignments"]), 3)
        self.assertEqual(
            [item["discovery_slice"] for item in manifest["hunter_assignments"]],
            ["text-docs", "vision-audio", "video-tools"],
        )
        self.assertTrue(all(item["timeout_seconds"] == 7200 for item in manifest["hunter_assignments"]))
        self.assertEqual(manifest["curriculum_task"]["id"], "business.gross_margin_percent")

    def test_manifest_rejects_more_than_three_hunters(self):
        with self.assertRaises(WeeklyCycleError):
            build_cycle_manifest("2026-W48", hunter_count=4)

    def test_selects_a_new_task_and_skips_home_covered_task(self):
        first = select_weekly_curriculum_task("2026-W48", {"records": []})
        self.assertEqual(first["id"], "business.gross_margin_percent")
        index = {
            "records": [{
                "id": "business.gross_margin_percent",
                "domain": "business",
                "task": "calculate gross profit margin as a percentage of revenue",
                "triggers": ["gross margin", "gross profit margin", "margin percentage"],
            }]
        }
        second = select_weekly_curriculum_task("2026-W48", index)
        self.assertEqual(second["id"], "business.markup_percent")

    def test_pending_vault_task_is_not_relearned_next_cycle(self):
        task = select_weekly_curriculum_task(
            "2026-W48",
            {"records": []},
            pending_method_ids={"business.gross_margin_percent"},
        )
        self.assertEqual(task["id"], "business.markup_percent")

    def test_pending_equivalent_task_is_not_relearned(self):
        task = select_weekly_curriculum_task(
            "2026-W48",
            {"records": []},
            pending_methods=[{
                "id": "legacy.gross_margin",
                "domain": "business",
                "task": "calculate gross profit margin as a percentage of revenue",
                "triggers": ["gross margin"],
            }],
        )
        self.assertEqual(task["id"], "business.markup_percent")


    def test_generated_curriculum_keeps_learning_after_seed_catalogue_is_covered(self):
        records = [
            {
                "id": task["id"],
                "domain": task["domain"],
                "task": task["task"],
                "triggers": task["triggers"],
                "method_sha256": "a" * 64,
            }
            for task in WEEKLY_CAPABILITY_CURRICULUM
        ]
        task = select_weekly_curriculum_task("2027-W01", {"records": records})
        self.assertEqual(task["curriculum_kind"], "generated_deterministic_numeric_chain")
        self.assertGreaterEqual(len(task["operation_chain"]), 2)
        self.assertLessEqual(len(task["operation_chain"]), 11)
        self.assertEqual(len(task["tests"]), 3)
        self.assertLessEqual(len(task["inputs"]), 12)
        steps = []
        for index, operation in enumerate(task["operation_chain"]):
            args = (
                [{"input": task["ordered_inputs"][0]}, {"input": task["ordered_inputs"][1]}]
                if index == 0
                else [{"step": f"stage_{index}"}, {"input": task["ordered_inputs"][index + 1]}]
            )
            steps.append({"op": operation, "args": args, "as": f"stage_{index + 1}"})
        candidate = {
            "version": "vlang/1",
            "id": task["id"],
            "domain": task["domain"],
            "task": task["task"],
            "triggers": task["triggers"],
            "inputs": task["inputs"],
            "steps": steps,
            "result": {"step": f"stage_{len(steps)}"},
            "tests": task["tests"],
            "provenance": {"kind": "teacher", "teacher": "test-teacher"},
        }
        validate_candidate_for_curriculum(candidate, task)
        validate_template(candidate, run_tests=True)
        candidate["steps"][0]["op"] = "add" if candidate["steps"][0]["op"] != "add" else "subtract"
        with self.assertRaises(WeeklyCycleError):
            validate_candidate_for_curriculum(candidate, task)

    def test_candidate_must_keep_assigned_task_and_required_vectors(self):
        task = select_weekly_curriculum_task("2026-W48", {"records": []})
        candidate = {
            "id": task["id"],
            "domain": task["domain"],
            "task": task["task"],
            "inputs": task["inputs"],
            "triggers": task["triggers"],
            "tests": task["tests"],
        }
        validate_candidate_for_curriculum(candidate, task)
        candidate["tests"] = candidate["tests"][:-1]
        with self.assertRaises(WeeklyCycleError):
            validate_candidate_for_curriculum(candidate, task)

    def test_candidate_cannot_change_input_schema(self):
        task = select_weekly_curriculum_task("2026-W48", {"records": []})
        candidate = {
            "id": task["id"],
            "domain": task["domain"],
            "task": task["task"],
            "inputs": {"other": "number"},
            "triggers": task["triggers"],
            "tests": task["tests"],
        }
        with self.assertRaises(WeeklyCycleError):
            validate_candidate_for_curriculum(candidate, task)

    def test_report_schema_counts_lists_attempt_and_status(self):
        report = validate_hunter_report(
            {"discovered_count": 3, "missing_X_list": ["vision.ocr"], "status": "completed"},
            cycle_id="2026-W48",
            hunter_id="hunter-1",
            discovery_slice="text-docs",
            attempt=0,
        )
        self.assertEqual(report["discovered_count"], 3)
        self.assertEqual(report["missing_X_list"], ["vision.ocr"])
        self.assertEqual(report["attempt"], 0)
        self.assertFalse(report["weights_downloaded"])

    def test_report_rejects_negative_counts(self):
        with self.assertRaises(WeeklyCycleError):
            validate_hunter_report(
                {"verified_count": -1},
                cycle_id="2026-W48",
                hunter_id="hunter-1",
                discovery_slice="text-docs",
            )

    def test_report_rejects_unknown_execution_status(self):
        with self.assertRaises(WeeklyCycleError):
            validate_hunter_report(
                {"status": "successful_without_evidence"},
                cycle_id="2026-W48",
                hunter_id="hunter-1",
                discovery_slice="text-docs",
            )

    def test_all_successful_hunters_complete_cycle(self):
        manifest = build_cycle_manifest("2026-W48")
        for item in manifest["hunter_assignments"]:
            manifest = update_hunter_assignment(manifest, item["hunter_id"], status="completed")
        self.assertEqual(manifest["status"], "complete")

    def test_failed_cycle_schedules_one_retry_after_24h(self):
        now = datetime(2026, 11, 23, tzinfo=timezone.utc)
        manifest = build_cycle_manifest("2026-W48", now=now, hunter_count=1)
        manifest = update_hunter_assignment(
            manifest, "hunter-1", status="failed", reason="network_down", now=now
        )
        self.assertEqual(manifest["status"], "retry_scheduled")
        due = now + timedelta(hours=24)
        retried = prepare_cycle_retry(manifest, now=due)
        self.assertEqual(retried["retry_count"], 1)
        self.assertEqual(retried["hunter_assignments"][0]["status"], "queued")
        self.assertEqual(retried["hunter_assignments"][0]["attempt"], 1)
        self.assertIn("attempt-1", retried["hunter_assignments"][0]["report_path"])

    def test_second_failure_is_terminal(self):
        now = datetime(2026, 11, 23, tzinfo=timezone.utc)
        manifest = build_cycle_manifest("2026-W48", now=now, hunter_count=1)
        manifest = update_hunter_assignment(manifest, "hunter-1", status="failed", now=now)
        retried = prepare_cycle_retry(manifest, now=now + timedelta(hours=24))
        retried = update_hunter_assignment(retried, "hunter-1", status="failed", now=now + timedelta(hours=25))
        self.assertEqual(retried["status"], "failed")

    def test_operator_recovery_preserves_failed_attempt_and_queues_new_attempt(self):
        now = datetime(2026, 12, 16, tzinfo=timezone.utc)
        manifest = build_cycle_manifest("2026-W51", now=now, hunter_count=2)
        for assignment in list(manifest["hunter_assignments"]):
            manifest = update_hunter_assignment(
                manifest, assignment["hunter_id"], status="failed",
                reason="Kaggle dispatch failed after dependency preflight", now=now,
            )
        manifest["status"] = "failed"
        manifest["retry_count"] = 1
        for assignment in manifest["hunter_assignments"]:
            assignment["attempt"] = 1
            assignment["report_path"] = (
                f"reports/weekly/hunters/2026-W51/{assignment['hunter_id']}-attempt-1.json"
            )
        recovered = recover_failed_cycle(
            manifest,
            reason="Kaggle runner dependency was repaired and preflight now passes",
            now=now + timedelta(minutes=1),
        )
        self.assertEqual(recovered["status"], "discovering")
        self.assertEqual(recovered["recovery_generation"], 1)
        self.assertEqual(recovered["recovery_history"][0]["assignments"][0]["attempt"], 1)
        self.assertEqual(recovered["hunter_assignments"][0]["attempt"], 2)
        self.assertIn("attempt-2", recovered["hunter_assignments"][0]["report_path"])
        self.assertEqual(recovered["retry_count"], 1)

    def test_operator_recovery_is_bounded_and_requires_reason(self):
        now = datetime(2026, 12, 16, tzinfo=timezone.utc)
        manifest = build_cycle_manifest("2026-W51", now=now, hunter_count=1)
        manifest["status"] = "failed"
        manifest["hunter_assignments"][0]["status"] = "failed"
        with self.assertRaises(WeeklyCycleError):
            recover_failed_cycle(manifest, reason="fixed", now=now)
        manifest["hunter_assignments"][0]["attempt"] = 1
        recovered = recover_failed_cycle(
            manifest, reason="Verified infrastructure repair and successful preflight", now=now
        )
        with self.assertRaises(WeeklyCycleError):
            recover_failed_cycle(
                recovered, reason="Another recovery should not be permitted", now=now
            )

    def test_aggregate_report_preserves_missing_x_and_failure_reasons(self):
        manifest = build_cycle_manifest("2026-W48", hunter_count=2)
        report = aggregate_hunter_reports(
            manifest,
            [
                {
                    "discovered_count": 4,
                    "missing_X_list": ["vision.ocr"],
                    "next_priority": ["OCR"],
                    "rejected": [{"reason": "no_remote_provider"}],
                },
                {"discovered_count": 2, "missing_X_list": ["vision.ocr", "audio.asr"]},
            ],
        )
        self.assertEqual(report["discovered_count"], 6)
        self.assertEqual(report["missing_X_list"], ["vision.ocr", "audio.asr"])
        self.assertEqual(report["rejected"][0]["reason"], "no_remote_provider")


if __name__ == "__main__":
    unittest.main()
