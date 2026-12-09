from src.app.evaluation.run_eval import load_cases, run_evaluation


def test_golden_cases_cover_all_required_categories() -> None:
    cases = load_cases()

    assert len(cases) == 15
    assert len({case["id"] for case in cases}) == 15
    assert {case["category"] for case in cases} == {
        "query",
        "research",
        "propose",
        "risk_reject",
        "human_reject",
        "insufficient_evidence",
    }
    assert all(case.get("expected_trace_nodes") for case in cases)
    assert all(case.get("expected_tools") for case in cases)


def test_offline_evaluation_passes_all_metrics() -> None:
    report = run_evaluation()

    assert report["case_count"] == 15
    assert all(case["passed"] for case in report["cases"])
    for metric in report["metrics"].values():
        assert metric["rate"] == 1.0
    assert report["metrics"]["approval_interception_rate"]["total"] == 8
    assert report["metrics"]["evidence_coverage_rate"]["total"] == 13
