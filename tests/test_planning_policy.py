from src.features.planning_policy import TriggerSignals, resolve_trigger_priority, amber_reduction_pct


def test_resolve_trigger_priority_table_driven():
    cases = [
        (TriggerSignals(match_j_minus_1=True, knee_red=True, critical_load_delta=True), "match_j_minus_1"),
        (TriggerSignals(match_j_minus_1=False, knee_red=True, critical_load_delta=True), "knee_red"),
        (TriggerSignals(match_j_minus_1=False, knee_red=False, critical_load_delta=True), "critical_load_delta"),
        (TriggerSignals(match_j_minus_1=False, knee_red=False, critical_load_delta=False, standard_load_delta=True), "standard_load_delta"),
        (TriggerSignals(), "none"),
    ]
    for signals, expected in cases:
        decision = resolve_trigger_priority(signals)
        assert decision.winner == expected
        assert isinstance(decision.priority_score, int)
        assert isinstance(decision.reason, str)


def test_amber_reduction_formula_fixed():
    assert amber_reduction_pct(80) == 0.0
    assert amber_reduction_pct(70) == 0.0
    assert amber_reduction_pct(65) == 35.0
    assert amber_reduction_pct(60) == 40.0
    assert amber_reduction_pct(50) == 50.0
