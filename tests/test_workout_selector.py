"""
Tests for WorkoutSelector: nearest-neighbor workout matching.
"""
import pytest
import json

from src.features.workout_selector import WorkoutSelector


@pytest.fixture
def selector():
    return WorkoutSelector(library_path="src/data/workout_library.json")


@pytest.fixture
def empty_selector(tmp_path):
    """Selector with empty library."""
    lib_path = tmp_path / "empty.json"
    lib_path.write_text("[]")
    return WorkoutSelector(library_path=str(lib_path))


class TestWorkoutSelector:
    def test_select_returns_dict(self, selector):
        result = selector.select_workout(100)
        assert result is not None
        assert isinstance(result, dict)

    def test_result_has_required_keys(self, selector):
        result = selector.select_workout(100)
        for key in ["selected_workout", "target_tss", "predicted_tss", "diff"]:
            assert key in result

    def test_best_match_for_recovery(self, selector):
        """Low TSS target should match a recovery workout."""
        result = selector.select_workout(30, "active_recovery")
        assert result is not None
        assert result["selected_workout"]["type"] == "active_recovery"

    def test_best_match_for_threshold(self, selector):
        result = selector.select_workout(100, "threshold")
        assert result is not None
        assert result["selected_workout"]["type"] == "threshold"

    def test_nearest_neighbor_accuracy(self, selector):
        """Selected workout TSS should be reasonably close to target."""
        result = selector.select_workout(85, "tempo")
        assert result["diff"] < 20  # Within 20 TSS

    def test_fallback_when_type_not_found(self, selector):
        """If type doesn't exist, should fall back to all workouts."""
        result = selector.select_workout(80, "nonexistent_type")
        assert result is not None

    def test_empty_library_returns_none(self, empty_selector):
        result = empty_selector.select_workout(80)
        assert result is None

    def test_missing_library_file(self, tmp_path):
        sel = WorkoutSelector(library_path=str(tmp_path / "nope.json"))
        result = sel.select_workout(80)
        assert result is None

    def test_diff_is_non_negative(self, selector):
        result = selector.select_workout(100)
        assert result["diff"] >= 0

    def test_extreme_high_tss(self, selector):
        """Very high TSS should still return a result (the highest available)."""
        result = selector.select_workout(500)
        assert result is not None

    def test_zero_tss(self, selector):
        """Zero TSS should match the lowest available workout."""
        result = selector.select_workout(0)
        assert result is not None
        assert result["selected_workout"]["tss"] <= 30

    def test_strict_running_filter_blocks_cycling_fallback(self, tmp_path):
        lib_path = tmp_path / "cycling_only.json"
        lib_path.write_text(
            json.dumps([
                {
                    "id": "bike_recup",
                    "name": "Bike Recovery",
                    "sport": "cycling",
                    "type": "active_recovery",
                    "duration_min": 45,
                    "tss": 25,
                }
            ])
        )
        selector = WorkoutSelector(library_path=str(lib_path), sport="running")
        result = selector.select_workout(
            80,
            target_type="anaerobic",
            strict_sport=True,
            allow_cross_training_recovery=False,
        )
        assert result is None

    def test_strict_running_allows_controlled_recovery_exception(self):
        selector = WorkoutSelector(library_path="src/data/workout_library.json", sport="running")
        result = selector.select_workout(
            20,
            target_type="active_recovery",
            strict_sport=True,
            allow_cross_training_recovery=True,
        )
        assert result is not None
        assert result["selected_workout"]["sport"] in {"running", "cycling"}

    def test_mobility_and_protect_library_is_varied(self, selector):
        mobility_sessions = [w for w in selector.library if w.get("sport") == "mobility" and w.get("type") == "mobility"]
        protect_sessions = [
            w for w in selector.library
            if "protect" in str(w.get("id", "")).lower() or "protect" in str(w.get("name", "")).lower()
        ]

        durations = {int(w.get("duration_min", 0)) for w in mobility_sessions}
        assert len(mobility_sessions) >= 12
        assert len(durations) >= 3
        assert len(protect_sessions) >= 6
