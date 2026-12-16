"""Regression tests for safe VORAX Hunter dispatch diagnostics."""
from scripts.vorax_weekly_coordinator import _error_summary, _safe_diagnostic_text


def test_dispatch_diagnostics_preserve_useful_error_and_redact_credentials():
    child_key = "child-secret-value-123"
    kaggle_token = "kaggle-secret-value-456"
    detail = (
        "403 Client Error: Forbidden; "
        "x-child-key: " + child_key + "; "
        "Authorization: Bearer " + kaggle_token + "; "
        "api_key=" + kaggle_token
    )

    safe = _safe_diagnostic_text(
        detail,
        secrets=(child_key, kaggle_token),
    )

    assert "403 Client Error: Forbidden" in safe
    assert child_key not in safe
    assert kaggle_token not in safe
    assert "[REDACTED]" in safe


def test_error_summary_keeps_runtime_error_detail():
    exc = RuntimeError("Kaggle CLI push exited with code 1: 401 Unauthorized")

    assert "401 Unauthorized" in _error_summary(exc)


def test_error_summary_redacts_long_token_like_values():
    token = "A" * 48
    safe = _error_summary(RuntimeError("submission rejected " + token))

    assert "submission rejected" in safe
    assert token not in safe
    assert "[REDACTED]" in safe


def test_diagnostic_output_is_bounded():
    safe = _safe_diagnostic_text("x" * 900)

    assert len(safe) == 500


class HunterAttemptCompatibilityTests(__import__("unittest").TestCase):
    def test_original_retry_and_operator_recovery_attempts_are_dispatchable(self):
        from scripts.vorax_weekly_coordinator import _valid_hunter_attempt

        for attempt in (0, 1, 2):
            with self.subTest(attempt=attempt):
                self.assertTrue(_valid_hunter_attempt(attempt))

    def test_attempt_values_outside_bounded_recovery_are_rejected(self):
        from scripts.vorax.weekly_coordinator import _valid_hunter_attempt

        for attempt in (-1, 3, True, "2", 2.0, None):
            with self.subTest(attempt=attempt):
                self.assertFalse(_valid_hunter_attempt(attempt))
