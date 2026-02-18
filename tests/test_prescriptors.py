"""
Tests for prescriptors: LinearPrescriptor, XGBoostPrescriptor, GeneticPlanner.
"""
import pytest
import numpy as np
import pandas as pd

from src.models.prescriptors import LinearPrescriptor, XGBoostPrescriptor, GeneticPlanner


# ===== LinearPrescriptor =====

class TestLinearPrescriptor:
    @pytest.fixture
    def fitted_linear(self):
        """Fit a linear model on synthetic data."""
        rng = np.random.default_rng(42)
        n = 200
        ctl = rng.uniform(30, 80, n)
        atl = rng.uniform(30, 100, n)
        load = rng.uniform(0, 200, n)
        X = np.column_stack([ctl, atl, load])
        # Target: perf = 0.5*CTL - 0.3*ATL + 0.1*Load + noise
        y = 0.5 * ctl - 0.3 * atl + 0.1 * load + rng.normal(0, 2, n)
        model = LinearPrescriptor()
        model.fit(X, y)
        return model

    def test_fit_sets_coefficients(self, fitted_linear):
        assert fitted_linear.coeffs is not None
        assert len(fitted_linear.coeffs) == 3
        assert fitted_linear.intercept is not None

    def test_predict_returns_correct_shape(self, fitted_linear):
        X = np.array([[50, 60, 100], [70, 80, 50]])
        pred = fitted_linear.predict(X)
        assert len(pred) == 2

    def test_invert_returns_non_negative(self, fitted_linear):
        load = fitted_linear.invert(current_ctl=50, current_atl=60, target_perf=20)
        assert load >= 0

    def test_invert_unfitted_returns_zero(self):
        model = LinearPrescriptor()
        load = model.invert(50, 60, 20)
        assert load == 0


# ===== XGBoostPrescriptor =====

class TestXGBoostPrescriptor:
    @pytest.fixture
    def fitted_xgb(self):
        rng = np.random.default_rng(42)
        n = 300
        ctl = rng.uniform(30, 80, n)
        atl = rng.uniform(30, 100, n)
        load = rng.uniform(0, 200, n)
        X = np.column_stack([ctl, atl, load])
        y = ctl - atl + rng.normal(0, 3, n)  # TSB-like target
        model = XGBoostPrescriptor()
        model.fit(X, y)
        return model

    def test_is_fitted_after_training(self, fitted_xgb):
        assert fitted_xgb.is_fitted()

    def test_not_fitted_initially(self):
        model = XGBoostPrescriptor()
        assert not model.is_fitted()

    def test_predict_shape(self, fitted_xgb):
        X = np.array([[50, 60, 80]])
        pred = fitted_xgb.predict(X)
        assert len(pred) == 1

    def test_save_load_roundtrip(self, fitted_xgb, tmp_path):
        path = str(tmp_path / "test_model.json")
        fitted_xgb.save(path)
        
        loaded = XGBoostPrescriptor()
        loaded.load(path)
        assert loaded.is_fitted()
        
        X = np.array([[50, 60, 80]])
        pred_orig = fitted_xgb.predict(X)
        pred_loaded = loaded.predict(X)
        assert abs(pred_orig[0] - pred_loaded[0]) < 1e-6

    def test_predict_recursive_pmc_length(self, fitted_xgb):
        results = fitted_xgb.predict_recursive_pmc(
            current_ctl=50, current_atl=60, daily_loads=[80, 90, 70, 0, 100]
        )
        assert len(results) == 5

    def test_predict_recursive_pmc_keys(self, fitted_xgb):
        results = fitted_xgb.predict_recursive_pmc(50, 60, [80])
        assert set(results[0].keys()) == {"ctl", "atl", "tsb"}

    def test_recursive_pmc_ctl_updates(self, fitted_xgb):
        """CTL should change after loading."""
        results = fitted_xgb.predict_recursive_pmc(50, 50, [200] * 7)
        assert results[-1]["ctl"] > 50  # High load should raise CTL

    def test_recursive_pmc_fallback_without_fit(self):
        """Unfitted model should use Banister fallback."""
        model = XGBoostPrescriptor()
        results = model.predict_recursive_pmc(50, 60, [80])
        assert len(results) == 1
        # Fallback TSB = CTL - ATL before update
        assert abs(results[0]["tsb"] - (50 - 60)) < 1e-6

    def test_optimize_load_bounded(self, fitted_xgb):
        features = np.array([50.0, 60.0, 100.0])
        load = fitted_xgb.optimize_load(features, target_perf=0)
        assert 0 <= load <= 300


# ===== GeneticPlanner =====

class TestGeneticPlanner:
    def test_generate_plan_length(self):
        planner = GeneticPlanner(current_ctl=50, current_atl=50)
        plan = planner.generate_plan(days=7)
        assert len(plan) == 7

    def test_plan_items_have_required_keys(self):
        planner = GeneticPlanner(current_ctl=50, current_atl=50)
        plan = planner.generate_plan(days=7)
        required_keys = {
            "day_index", "day_load_tss", "predicted_ctl", "predicted_atl",
            "predicted_tsb", "is_fixed_event", "target_type", "workout",
            "prescribed_sport", "safety_flags", "risk_score", "why",
            "metabolic_load", "mechanical_load", "readiness_score", "readiness_level",
            "calibration_confidence", "calibration_uncertainty", "calibration_mode",
            "readiness_data_quality", "trigger_winner", "amber_reduction_pct",
            "cooldown_state", "lock_state"
        }
        for item in plan:
            assert required_keys.issubset(item.keys()), f"Missing keys: {required_keys - set(item.keys())}"

    def test_running_focus_disables_cycling_by_default(self):
        planner = GeneticPlanner(current_ctl=50, current_atl=50, sport="running")
        plan = planner.generate_plan(days=7)
        for item in plan:
            assert item["prescribed_sport"] != "cycling"

    def test_knee_red_forces_no_running_sessions(self):
        planner = GeneticPlanner(current_ctl=55, current_atl=55, sport="running", knee_red=True)
        plan = planner.generate_plan(days=7)
        assert all(not (item["prescribed_sport"] == "running" and item["day_load_tss"] > 0) for item in plan)

    def test_match_j_minus_1_cap_applied(self):
        planner = GeneticPlanner(
            current_ctl=60,
            current_atl=60,
            sport="running",
            fixed_event_types={1: "match"},
        )
        plan = planner.generate_plan(days=7)
        assert plan[0]["day_load_tss"] <= 25.0

    def test_zero_load_fallback_uses_mobility_session(self):
        planner = GeneticPlanner(
            current_ctl=20,
            current_atl=20,
            sport="running",
            min_rest_days=7,
            max_high_intensity_days=0,
        )
        plan = planner.generate_plan(days=7)
        zero_days = [item for item in plan if float(item["day_load_tss"]) <= 0.1]
        assert zero_days, "Expected at least one zero-load day"
        assert any(item["prescribed_sport"] == "mobility" for item in zero_days)

    def test_safety_constraints_min_rest_and_max_intensity(self):
        planner = GeneticPlanner(
            current_ctl=60,
            current_atl=60,
            sport="running",
            max_high_intensity_days=2,
            min_rest_days=1,
        )
        plan = planner.generate_plan(days=7)
        high_days = sum(1 for item in plan if item["day_load_tss"] >= 120)
        rest_threshold = 45 if planner.mechanical_conservative_mode else 35
        rest_days = sum(1 for item in plan if item["day_load_tss"] <= rest_threshold)
        assert high_days <= 2
        assert rest_days >= 1

    def test_kill_switch_red_readiness_overrides_day0(self):
        planner = GeneticPlanner(current_ctl=60, current_atl=60, sport="running")
        planner.readiness_level = "red"
        planner.readiness_score = 25.0
        planner.readiness_flags = ["hrv_suppressed"]
        planner.readiness_hard_override_allowed = True
        plan = planner.generate_plan(days=7)
        assert plan[0]["day_load_tss"] == 0.0
        assert "kill_switch_readiness_red" in plan[0]["safety_flags"]
        assert "hysteresis" in plan[0]["why"]
        assert "0 TSS" in plan[0]["why"]

    def test_fail_safe_blocks_hard_override_on_low_quality(self):
        planner = GeneticPlanner(current_ctl=60, current_atl=60, sport="running")
        planner.readiness_level = "red"
        planner.readiness_score = 25.0
        planner.readiness_data_quality = 0.35
        planner.readiness_hard_override_allowed = False
        planner.readiness_cooldown_active = False
        plan = planner.generate_plan(days=7)
        assert "kill_switch_readiness_red" not in plan[0]["safety_flags"]
        assert "kill_switch_soft_guard" in plan[0]["safety_flags"]
        assert "readiness_quality_low_no_hard_override" in plan[0]["safety_flags"]

    def test_cooldown_blocks_hard_override(self):
        planner = GeneticPlanner(current_ctl=60, current_atl=60, sport="running")
        planner.readiness_level = "red"
        planner.readiness_score = 25.0
        planner.readiness_data_quality = 0.9
        planner.readiness_hard_override_allowed = False
        planner.readiness_cooldown_active = True
        plan = planner.generate_plan(days=7)
        assert "kill_switch_readiness_red" not in plan[0]["safety_flags"]
        assert "readiness_cooldown_active" in plan[0]["safety_flags"]

    def test_low_calibration_confidence_triggers_conservative_mode(self):
        planner = GeneticPlanner(current_ctl=50, current_atl=50, sport="running")
        planner.mechanical_conservative_mode = True
        planner.mechanical_confidence = 0.2
        planner.mechanical_uncertainty = 0.35
        plan = planner.generate_plan(days=7)
        assert all(item["calibration_mode"] == "conservative" for item in plan)
        assert any("low_calibration_confidence" in item["safety_flags"] for item in plan)

    def test_fixed_events_respected(self):
        """Fixed events should appear at their specified days with correct TSS."""
        fixed = {2: 150.0, 5: 70.0}
        planner = GeneticPlanner(current_ctl=50, current_atl=50, fixed_events=fixed)
        plan = planner.generate_plan(days=7)
        
        assert abs(plan[2]["day_load_tss"] - 150.0) < 1.0
        assert plan[2]["is_fixed_event"] is True
        assert abs(plan[5]["day_load_tss"] - 70.0) < 1.0
        assert plan[5]["is_fixed_event"] is True

    def test_non_fixed_days_are_free(self):
        fixed = {0: 150.0}
        planner = GeneticPlanner(current_ctl=50, current_atl=50, fixed_events=fixed)
        plan = planner.generate_plan(days=7)
        assert plan[1]["is_fixed_event"] is False

    def test_tss_values_reasonable(self):
        """GA should not produce extreme TSS values."""
        planner = GeneticPlanner(current_ctl=50, current_atl=50)
        plan = planner.generate_plan(days=7)
        for item in plan:
            assert 0 <= item["day_load_tss"] <= 300

    def test_ctl_increases_with_training(self):
        """Plan should generally increase CTL from starting value."""
        planner = GeneticPlanner(current_ctl=40, current_atl=40)
        plan = planner.generate_plan(days=14)
        final_ctl = plan[-1]["predicted_ctl"]
        # GA should optimize for CTL gain
        assert final_ctl > 40

    def test_simulate_pmc_consistency(self):
        """Internal PMC simulation should produce consistent CTL/ATL/TSB."""
        planner = GeneticPlanner(current_ctl=50, current_atl=60)
        solution = [80.0, 90.0, 0.0, 70.0, 100.0]
        results = planner._simulate_pmc(solution)
        for r in results:
            expected_tsb = r["ctl"] - r["atl"]
            assert abs(r["tsb"] - expected_tsb) < 1e-6

    def test_fixed_events_override_in_simulation(self):
        """_simulate_pmc should use fixed event TSS, not the solution value."""
        fixed = {1: 200.0}
        planner = GeneticPlanner(current_ctl=50, current_atl=50, fixed_events=fixed)
        results = planner._simulate_pmc([50.0, 50.0, 50.0])
        # Day 1 should use 200 TSS, not 50
        assert results[1]["tss"] == 200.0
