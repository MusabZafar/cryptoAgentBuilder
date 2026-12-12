"""The prospective skill diagnostic uses spaced, paired observations."""
from datetime import date, timedelta

from domain.forecast_skill import paired_skill_diagnostic


def test_exact_sign_tail_and_multiple_horizon_threshold():
    start = date(2026, 1, 1)
    rows = [(start + timedelta(days=6 * i), 0.01, 0.02) for i in range(30)]
    report = paired_skill_diagnostic(rows, 5)
    assert report["nonoverlapping_n"] == 30
    assert report["wins"] == 30
    assert report["one_sided_sign_p"] == 2 ** -30
    assert report["diagnostic_pass"] is True
    assert paired_skill_diagnostic(rows, 5, family_tests=1_000_000_000)["diagnostic_pass"] is False


def test_overlapping_origins_and_ties_do_not_create_skill():
    start = date(2026, 1, 1)
    rows = [(start + timedelta(days=i), 0.01, 0.02) for i in range(30)]
    report = paired_skill_diagnostic(rows, 30)
    assert report["nonoverlapping_n"] == 1
    assert report["diagnostic_pass"] is False
    ties = paired_skill_diagnostic([(start, 0.02, 0.02)], 5)
    assert ties["one_sided_sign_p"] is None
    assert ties["ties"] == 1
