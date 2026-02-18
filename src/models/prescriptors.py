import numpy as np
import pandas as pd
from sklearn.linear_model import Ridge
import xgboost as xgb
from scipy.optimize import minimize
import pygad
import logging
from typing import Optional
from src.features.planning_policy import amber_reduction_pct

logger = logging.getLogger(__name__)


class LinearPrescriptor:
    """
    Niveau 1 : Modèle Linéaire (Ridge).
    Simple, transparent et permet une inversion algébrique directe.
    """
    def __init__(self):
        self.model = Ridge(alpha=1.0)
        self.coeffs = None
        self.intercept = None

    def fit(self, X, y):
        self.model.fit(X, y)
        self.coeffs = self.model.coef_
        self.intercept = self.model.intercept_

    def predict(self, X):
        return self.model.predict(X)

    def invert(self, current_ctl, current_atl, target_perf):
        """
        Détermine la charge nécessaire pour atteindre la performance cible.
        P = intercept + (b1 * CTL) + (b2 * ATL) + (b3 * Load)
        => Load = (P - intercept - b1*CTL - b2*ATL) / b3
        """
        if self.coeffs is None:
            return 0

        beta_ctl, beta_atl, beta_load = self.coeffs

        baseline = self.intercept + (beta_ctl * current_ctl) + (beta_atl * current_atl)

        if abs(beta_load) < 1e-6:
            return 0

        required_load = (target_perf - baseline) / beta_load
        return max(0, float(required_load))


class XGBoostPrescriptor:
    """
    Niveau 2 : Modèle non-linéaire (XGBoost).
    Gère les interactions complexes. Inversion par optimisation numérique.
    """
    def __init__(self):
        self.model = xgb.XGBRegressor(
            n_estimators=100,
            learning_rate=0.1,
            missing=np.nan
        )
        self._is_fitted = False

    def fit(self, X, y):
        self.model.fit(X, y)
        self._is_fitted = True

    def predict(self, X):
        return self.model.predict(X)

    def is_fitted(self):
        return self._is_fitted

    def save(self, path):
        """Sauvegarde le modèle en format JSON/UBJSON."""
        self.model.save_model(path)

    def load(self, path):
        """Charge le modèle depuis un fichier."""
        self.model.load_model(path)
        self._is_fitted = True

    def predict_recursive_pmc(self, current_ctl, current_atl, daily_loads):
        """
        Prédit récursivement le TSB futur en utilisant le modèle XGBoost.
        À chaque jour, on prédit le TSB du lendemain à partir de [CTL, ATL, Load],
        puis on met à jour CTL/ATL via Banister pour le jour suivant.

        Retourne une liste de dicts {ctl, atl, tsb} pour chaque jour.
        """
        results = []
        ctl = float(current_ctl)
        atl = float(current_atl)

        tau_ctl = 42
        tau_atl = 7

        for load in daily_loads:
            load = float(load)

            if self._is_fitted:
                # Use XGBoost to predict next-day TSB
                X = np.array([[ctl, atl, load]])
                predicted_tsb = float(self.model.predict(X)[0])
            else:
                # Fallback: Banister analytical TSB
                predicted_tsb = ctl - atl

            # Update CTL/ATL via Banister recursive formula
            atl = (atl * np.exp(-1 / tau_atl)) + (load * (1 - np.exp(-1 / tau_atl)))
            ctl = (ctl * np.exp(-1 / tau_ctl)) + (load * (1 - np.exp(-1 / tau_ctl)))

            results.append({
                'ctl': ctl,
                'atl': atl,
                'tsb': predicted_tsb,
            })

        return results

    def optimize_load(self, current_features, target_perf):
        """
        Trouve la charge optimale en minimisant la fonction objectif.
        """
        def _objective(proposed_load):
            features = current_features.copy()
            features[-1] = proposed_load[0]
            pred = self.model.predict(features.reshape(1, -1))[0]
            return (pred - target_perf) ** 2 + 0.01 * (proposed_load[0] ** 2)

        res = minimize(
            _objective,
            x0=[100.0],
            bounds=[(0, 300)],
            method='SLSQP'
        )
        return float(res.x[0])


class GeneticPlanner:
    """
    Niveau 3 : Planification Long Terme.
    Optimise une séquence de charges sur N jours pour maximiser la perf finale (CTL)
    tout en respectant les contraintes physiologiques.

    Supporte des événements fixes (matchs, entraînements obligatoires)
    dont la charge est imposée et non optimisable.
    """
    def __init__(
        self,
        current_ctl,
        current_atl,
        xgb_model=None,
        fixed_events=None,
        fixed_event_types=None,
        sport=None,
        allow_cross_training_recovery=False,
        max_high_intensity_days=2,
        min_rest_days=1,
        knee_pain_score=0.0,
        knee_red=False,
        trigger_winner="none",
    ):
        """
        Args:
            current_ctl: CTL actuel de l'athlète
            current_atl: ATL actuel de l'athlète
            xgb_model: XGBoostPrescriptor optionnel pour enrichir les prédictions
            fixed_events: dict {day_index: tss} pour les événements fixes (0-indexed)
        """
        self.initial_ctl = float(current_ctl)
        self.initial_atl = float(current_atl)
        self.xgb_model = xgb_model
        self.fixed_events = fixed_events or {}
        self.fixed_event_types = fixed_event_types or {}
        self.sport = sport
        self.allow_cross_training_recovery = bool(allow_cross_training_recovery)
        self.max_high_intensity_days = max(0, int(max_high_intensity_days))
        self.min_rest_days = max(0, int(min_rest_days))
        self.high_intensity_threshold = 120.0
        self.rest_day_threshold = 35.0
        self.readiness_score: Optional[float] = None
        self.readiness_level: Optional[str] = None
        self.readiness_flags = []
        self.readiness_data_quality = 1.0
        self.readiness_hard_override_allowed = True
        self.readiness_cooldown_active = False
        self.readiness_negative_signals_count = 0
        self.readiness_hysteresis_streak_days = 0
        self.knee_pain_score = float(knee_pain_score or 0.0)
        self.knee_red = bool(knee_red)
        self.trigger_winner = trigger_winner

        # Athlete-specific mechanical calibration (updated by API layer).
        self.mechanical_factor = 1.05 if self.sport == "running" else 0.75 if self.sport == "cycling" else 1.0
        self.mechanical_confidence = 0.0
        self.mechanical_uncertainty = 0.30
        self.mechanical_bounds = (0.85, 1.35)
        self.mechanical_conservative_mode = True
        self.mechanical_calibration_flags = ["uninitialized_calibration"]

        # Banister constants
        self.tau_ctl = 42
        self.tau_atl = 7

    def _match_j_minus_1_indices(self, horizon_days):
        indices = []
        for day_index, event_type in self.fixed_event_types.items():
            if event_type == "match" and 0 <= day_index - 1 < horizon_days:
                indices.append(day_index - 1)
        return sorted(set(indices))

    def _simulate_pmc(self, solution):
        """Simule le PMC pour une séquence de charges, en imposant les fixed events."""
        current_ctl = self.initial_ctl
        current_atl = self.initial_atl
        daily_results = []

        for i, daily_tss in enumerate(solution):
            # Impose fixed event TSS if applicable
            if i in self.fixed_events:
                daily_tss = self.fixed_events[i]

            current_atl = (current_atl * np.exp(-1 / self.tau_atl)) + (daily_tss * (1 - np.exp(-1 / self.tau_atl)))
            current_ctl = (current_ctl * np.exp(-1 / self.tau_ctl)) + (daily_tss * (1 - np.exp(-1 / self.tau_ctl)))
            tsb = current_ctl - current_atl

            daily_results.append({
                'tss': float(daily_tss),
                'ctl': current_ctl,
                'atl': current_atl,
                'tsb': tsb,
            })

        return daily_results

    def _effective_thresholds(self):
        """Returns safety thresholds adapted to calibration confidence."""
        high_thr = float(self.high_intensity_threshold)
        rest_thr = float(self.rest_day_threshold)

        if self.mechanical_conservative_mode:
            high_thr = min(high_thr, 110.0)
            rest_thr = max(rest_thr, 45.0)

        return high_thr, rest_thr

    def fitness_func(self, ga_instance, solution, solution_idx):
        """Fitness function for the Genetic Algorithm."""
        # Override fixed event days in the solution
        for i, tss in self.fixed_events.items():
            if i < len(solution):
                solution[i] = tss

        results = self._simulate_pmc(solution)
        penalty = 0
        high_thr, rest_thr = self._effective_thresholds()

        for r in results:
            # 1. Zone Rouge (Risque Blessure/Maladie)
            if r['tsb'] < -35:
                penalty += 1000 + (abs(r['tsb']) - 35) * 200

            # 2. Plafond Humain
            if r['tss'] > 300:
                penalty += 1000 + (r['tss'] - 300) * 10
            if r['tss'] < 0:
                penalty += 1000

            # 3. Fatigue Aiguë excessive
            if r['atl'] > 150:
                penalty += 200

        high_intensity_days = sum(1 for r in results if r['tss'] >= high_thr)
        if high_intensity_days > self.max_high_intensity_days:
            penalty += 1200 * (high_intensity_days - self.max_high_intensity_days)

        required_rest_days = self.min_rest_days + (1 if self.mechanical_conservative_mode else 0)
        rest_days = sum(1 for r in results if r['tss'] <= rest_thr)
        if rest_days < required_rest_days:
            penalty += 1500 * (required_rest_days - rest_days)

        for i in range(1, len(results)):
            if (
                results[i]['tss'] >= high_thr
                and results[i - 1]['tss'] >= high_thr
            ):
                penalty += 500

        if self.mechanical_conservative_mode:
            penalty += 400

        # 4. Monotonie: punir si tous les jours se ressemblent
        # Exclure les fixed events du calcul de monotonie
        free_loads = [solution[i] for i in range(len(solution)) if i not in self.fixed_events]
        if len(free_loads) > 1:
            load_std = np.std(free_loads)
            if load_std < 20:
                penalty += 500

        # Score Final : maximiser le gain de Fitness (CTL)
        final_ctl = results[-1]['ctl']
        fitness_gain = (final_ctl - self.initial_ctl) * 100

        return fitness_gain - penalty

    def _enforce_safety_constraints(self, solution):
        """Apply deterministic safety rules on the final GA solution."""
        bounded = [max(0.0, min(300.0, float(v))) for v in solution]
        high_thr, rest_thr = self._effective_thresholds()

        for i, tss in self.fixed_events.items():
            if i < len(bounded):
                bounded[i] = float(tss)

        free_indices = [i for i in range(len(bounded)) if i not in self.fixed_events]

        required_rest_days = self.min_rest_days + (1 if self.mechanical_conservative_mode else 0)
        rest_days = [i for i, load in enumerate(bounded) if load <= rest_thr]
        missing_rest = max(0, required_rest_days - len(rest_days))
        if missing_rest and free_indices:
            candidate_indices = sorted(free_indices, key=lambda idx: bounded[idx])
            for idx in candidate_indices[:missing_rest]:
                bounded[idx] = 0.0

        if self.max_high_intensity_days >= 0:
            high_indices = [i for i, load in enumerate(bounded) if load >= high_thr and i in free_indices]
            if len(high_indices) > self.max_high_intensity_days:
                keep = set(sorted(high_indices, key=lambda idx: bounded[idx], reverse=True)[:self.max_high_intensity_days])
                for idx in high_indices:
                    if idx not in keep:
                        bounded[idx] = high_thr - 10.0

        for i in range(1, len(bounded)):
            if i in self.fixed_events:
                continue
            prev_high = bounded[i - 1] >= high_thr
            curr_high = bounded[i] >= high_thr
            if prev_high and curr_high:
                bounded[i] = high_thr - 10.0

        if self.mechanical_conservative_mode:
            for i in free_indices:
                bounded[i] = min(bounded[i], high_thr)

        for idx in self._match_j_minus_1_indices(len(bounded)):
            if idx not in self.fixed_events:
                bounded[idx] = min(bounded[idx], 25.0)

        return bounded

    def _apply_knee_rule_to_item(self, plan_item, selector):
        """When knee red, enforce zero running sessions by converting to cycling equivalent."""
        if not self.knee_red:
            return plan_item

        if plan_item.get("prescribed_sport") != "running" and "Run" not in plan_item.get("workout", ""):
            return plan_item

        target_tss = float(plan_item.get("day_load_tss", 0.0))
        if self.knee_pain_score >= 7.0:
            target_tss = min(target_tss, 18.0)
        replacement = selector.select_workout(
            target_tss,
            target_type=plan_item.get("target_type") or "active_recovery",
            sport="cycling",
            strict_sport=True,
            allow_cross_training_recovery=True,
        )

        if replacement:
            plan_item["workout"] = replacement["selected_workout"]["name"]
            plan_item["details"] = replacement["selected_workout"]
            plan_item["diff"] = replacement["diff"]
        else:
            plan_item["workout"] = "Free Ride"
            plan_item["details"] = None

        plan_item["prescribed_sport"] = "cycling"
        plan_item["day_load_tss"] = target_tss
        if "knee_run_to_bike_conversion" not in plan_item["safety_flags"]:
            plan_item["safety_flags"].append("knee_run_to_bike_conversion")
        if plan_item.get("is_fixed_event"):
            plan_item["safety_flags"].append("fixed_event_converted_to_bike")
        plan_item["why"] = (
            f"Knee protection rule applied (pain={self.knee_pain_score:.1f}/10): "
            f"running replaced by low-impact cycling around {target_tss:.0f} TSS."
        )
        return plan_item

    def _assert_invariants(self, structured_plan):
        """Hard invariants that must never be violated."""
        for item in structured_plan:
            if item["day_index"] in self._match_j_minus_1_indices(len(structured_plan)):
                if float(item["day_load_tss"]) > 25.0:
                    raise ValueError("invariant_failed_j_minus_1_cap")

            if self.knee_red and item.get("prescribed_sport") == "running" and float(item.get("day_load_tss", 0.0)) > 0:
                raise ValueError("invariant_failed_knee_running_session")

    def _risk_assessment(self, day_index, daily_load, tsb, schedule):
        """Return (risk_score, safety_flags) for one day."""
        score = 10.0
        flags = []
        high_thr, _ = self._effective_thresholds()

        if daily_load >= high_thr:
            score += 25
            flags.append("high_intensity")
        if daily_load > 180:
            score += 15
            flags.append("very_high_load")
        if tsb < -20:
            score += 20
            flags.append("low_tsb")
        if tsb < -35:
            score += 25
            flags.append("critical_tsb")

        if day_index > 0:
            prev_load = schedule[day_index - 1]['day_load_tss']
            if prev_load >= high_thr and daily_load >= high_thr:
                score += 20
                flags.append("back_to_back_intensity")

        if self.mechanical_conservative_mode:
            score += 10
            flags.append("low_calibration_confidence")

        return round(min(100.0, score), 1), flags

    def _split_load_components(self, daily_load, prescribed_sport, target_type):
        """
        Splits total load into metabolic and mechanical components.
        Running carries higher mechanical stress than cycling for same metabolic load.
        """
        daily_load = float(daily_load)
        sport = prescribed_sport or self.sport or "mixed"

        if sport == "running":
            lower_bound, upper_bound = self.mechanical_bounds
            mech_factor = float(self.mechanical_factor)
            if target_type in {"threshold", "vo2max"}:
                mech_factor += 0.10
            elif target_type == "active_recovery":
                mech_factor -= 0.08

            if self.mechanical_conservative_mode:
                mech_factor += min(0.12, self.mechanical_uncertainty * 0.5)

            mech_factor = float(np.clip(mech_factor, lower_bound, upper_bound))
            metabolic = daily_load
            mechanical = daily_load * mech_factor
        elif sport == "cycling":
            mech_factor = 0.75
            if target_type in {"threshold", "vo2max"}:
                mech_factor = 0.85
            metabolic = daily_load
            mechanical = daily_load * mech_factor
        else:
            metabolic = daily_load
            mechanical = daily_load

        return round(metabolic, 1), round(mechanical, 1)

    def _apply_readiness_kill_switch(self, plan_item):
        """Overrides first day intensity when readiness is red/orange."""
        if self.readiness_level is None:
            return plan_item

        if plan_item["day_index"] != 0 or plan_item.get("is_fixed_event"):
            return plan_item

        if self.readiness_level == "red":
            if self.readiness_hard_override_allowed:
                plan_item["day_load_tss"] = 0.0
                plan_item["target_type"] = "active_recovery"
                plan_item["workout"] = "Rest Day"
                plan_item["details"] = None
                plan_item["safety_flags"].append("kill_switch_readiness_red")
                plan_item["why"] = (
                    "Readiness remained red across hysteresis checks; day 0 is forced to full rest "
                    "(0 TSS) to reduce acute injury risk."
                )
            else:
                high_thr, _ = self._effective_thresholds()
                plan_item["day_load_tss"] = min(plan_item["day_load_tss"], high_thr - 20.0)
                plan_item["target_type"] = "endurance"
                plan_item["workout"] = "Adjusted Easy Session"
                plan_item["details"] = None
                plan_item["safety_flags"].append("kill_switch_soft_guard")
                if self.readiness_data_quality < 0.55:
                    plan_item["safety_flags"].append("readiness_quality_low_no_hard_override")
                if self.readiness_cooldown_active:
                    plan_item["safety_flags"].append("readiness_cooldown_active")
                plan_item["why"] = (
                    "Readiness is red but hard override is blocked by data-quality guard or cooldown; "
                    "session is downgraded to controlled endurance."
                )
        elif self.readiness_level == "orange" and plan_item["day_load_tss"] >= self._effective_thresholds()[0]:
            plan_item["day_load_tss"] = self._effective_thresholds()[0] - 20.0
            plan_item["target_type"] = "endurance"
            plan_item["workout"] = "Adjusted Easy Session"
            plan_item["details"] = None
            plan_item["safety_flags"].append("kill_switch_readiness_orange")
            plan_item["why"] = "Readiness is orange, so high intensity is capped to a controlled endurance session."

        return plan_item

    def generate_plan(self, days=7):
        """
        Génère un plan optimisé de N jours via Algorithme Génétique.
        Retourne une liste structurée avec workout sélectionné pour chaque jour.
        """
        mutation_num_genes = max(1, int(round(days * 0.2)))
        ga = pygad.GA(
            num_generations=100,
            num_parents_mating=10,
            fitness_func=self.fitness_func,
            sol_per_pop=50,
            num_genes=days,
            gene_space={'low': 0, 'high': 250},
            save_best_solutions=False,
            suppress_warnings=True,
            mutation_num_genes=mutation_num_genes,
            keep_parents=2
        )
        ga.run()
        solution, solution_fitness, _ = ga.best_solution()

        # Override fixed events in the final solution
        for i, tss in self.fixed_events.items():
            if i < len(solution):
                solution[i] = tss

        solution = self._enforce_safety_constraints(solution)

        if self.readiness_score is not None:
            amber_pct_all = amber_reduction_pct(self.readiness_score)
        else:
            amber_pct_all = 0.0

        for idx in range(len(solution)):
            if idx in self.fixed_events:
                continue
            if idx in self._match_j_minus_1_indices(len(solution)):
                solution[idx] = min(float(solution[idx]), 25.0)
            if amber_pct_all > 0:
                solution[idx] = max(0.0, float(solution[idx]) * (1.0 - (amber_pct_all / 100.0)))

        # Simulate final PMC and build structured plan
        from src.features.workout_selector import WorkoutSelector
        selector = WorkoutSelector(sport=self.sport)

        results = self._simulate_pmc(solution)
        structured_plan = []

        for i, (daily_load, r) in enumerate(zip(solution, results)):
            daily_load = float(daily_load)
            amber_pct = amber_pct_all

            # Determine workout type heuristic
            if daily_load < 40:
                target_type = "active_recovery"
            elif daily_load < 90:
                target_type = "endurance"
            elif daily_load < 120:
                target_type = "tempo"
            elif daily_load < 180:
                target_type = "threshold"
            else:
                target_type = "vo2max"

            # Is this a fixed event?
            is_fixed = i in self.fixed_events

            strict_running = bool(self.sport)
            if daily_load <= 0.1 and not is_fixed:
                w = selector.select_random_workout(sport="mobility", workout_type="mobility")
            else:
                w = selector.select_workout(
                    daily_load,
                    target_type,
                    sport=self.sport,
                    strict_sport=strict_running,
                    allow_cross_training_recovery=self.allow_cross_training_recovery,
                )

            plan_item = {
                "day_index": i,
                "day_load_tss": daily_load,
                "predicted_ctl": float(r['ctl']),
                "predicted_atl": float(r['atl']),
                "predicted_tsb": float(r['tsb']),
                "is_fixed_event": is_fixed,
                "target_type": target_type,
                "workout": "Rest Day",
                "details": None,
                "diff": 0,
                "prescribed_sport": self.sport or "mixed",
                "safety_flags": [],
                "risk_score": 0.0,
                "why": "Low-load day selected to absorb fatigue while keeping movement continuity.",
                "trigger_winner": self.trigger_winner,
                "amber_reduction_pct": round(float(amber_pct), 2),
                "cooldown_state": None,
                "lock_state": None,
                "calibration_confidence": float(self.mechanical_confidence),
                "calibration_uncertainty": float(self.mechanical_uncertainty),
                "calibration_mode": "conservative" if self.mechanical_conservative_mode else "calibrated",
                "readiness_data_quality": float(self.readiness_data_quality),
            }

            if w and not is_fixed:
                plan_item["workout"] = w['selected_workout']['name']
                plan_item["details"] = w['selected_workout']
                plan_item["diff"] = w['diff']
                plan_item["prescribed_sport"] = w['selected_workout'].get('sport', self.sport or 'mixed')
                if plan_item["prescribed_sport"] == 'cycling' and self.sport == 'running':
                    plan_item["why"] = (
                        "Running recovery slot switched to cycling protect session because no strict running "
                        "recovery workout matched constraints."
                    )
                    plan_item["safety_flags"].append("cross_training_recovery_exception")
                else:
                    selected = w["selected_workout"]
                    plan_item["why"] = (
                        f"Selected '{selected['name']}' ({selected.get('sport', 'mixed')}, {selected.get('type', 'session')}) "
                        f"to target {daily_load:.0f} TSS (gap {w['diff']:.0f} TSS)."
                    )
            elif daily_load > 10 and not is_fixed:
                if self.sport == "running":
                    plan_item["workout"] = "Free Run"
                elif self.sport == "cycling":
                    plan_item["workout"] = "Free Ride"
                else:
                    plan_item["workout"] = "Free Session"
                plan_item["why"] = (
                    f"No library workout matched sport='{self.sport or 'mixed'}' and type='{target_type}'; "
                    "falling back to free session while preserving planned load."
                )

            if is_fixed:
                plan_item["why"] = "Session locked by user fixed-event constraint."
                plan_item["safety_flags"].append("fixed_event")

            plan_item = self._apply_knee_rule_to_item(plan_item, selector)

            plan_item = self._apply_readiness_kill_switch(plan_item)

            if self.readiness_score is not None:
                plan_item["readiness_score"] = float(self.readiness_score)
                plan_item["readiness_level"] = self.readiness_level
                if self.readiness_flags:
                    for readiness_flag in self.readiness_flags:
                        if readiness_flag not in plan_item["safety_flags"]:
                            plan_item["safety_flags"].append(readiness_flag)
            else:
                plan_item["readiness_score"] = None
                plan_item["readiness_level"] = None

            if self.mechanical_calibration_flags:
                for calibration_flag in self.mechanical_calibration_flags:
                    if calibration_flag not in plan_item["safety_flags"]:
                        plan_item["safety_flags"].append(calibration_flag)

            metabolic_load, mechanical_load = self._split_load_components(
                plan_item["day_load_tss"],
                plan_item["prescribed_sport"],
                plan_item["target_type"],
            )
            plan_item["metabolic_load"] = metabolic_load
            plan_item["mechanical_load"] = mechanical_load
            if mechanical_load > metabolic_load * 1.15:
                plan_item["safety_flags"].append("mechanical_stress_elevated")

            risk_score, risk_flags = self._risk_assessment(
                i,
                float(plan_item["day_load_tss"]),
                float(r['tsb']),
                structured_plan + [plan_item],
            )
            plan_item["risk_score"] = risk_score
            for flag in risk_flags:
                if flag not in plan_item["safety_flags"]:
                    plan_item["safety_flags"].append(flag)

            structured_plan.append(plan_item)

        self._assert_invariants(structured_plan)

        logger.info(
            f"Plan generated: fitness={solution_fitness:.1f}, "
            f"CTL {self.initial_ctl:.1f}->{results[-1]['ctl']:.1f}, "
            f"final TSB={results[-1]['tsb']:.1f}"
        )

        return structured_plan
