import json
import os
import logging
import random
from typing import List, Dict, Optional, Any

logger = logging.getLogger(__name__)

class WorkoutSelector:
    """
    Module de traduction : Charge (TSS) -> Séance Concrète.
    Utilise une approche de 'Best Match' dans une librairie.
    """
    
    def __init__(self, library_path="src/data/workout_library.json", sport: Optional[str] = None):
        # Load library
        if not os.path.exists(library_path):
            logger.warning(f"Library not found at {library_path}, using empty list.")
            self.library = []
        else:
            with open(library_path, 'r') as f:
                self.library = json.load(f)
        self.sport = sport
                
    def select_workout(
        self,
        target_tss: float,
        target_type: Optional[str] = None,
        sport: Optional[str] = None,
        strict_sport: bool = False,
        allow_cross_training_recovery: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """
        Trouve la séance la plus proche du TSS cible.
        Si target_type est spécifié, filtre par type.
        Si sport est spécifié, filtre par sport.
        """
        candidates = self.library

        # 1. Filtre par sport
        desired_sport = sport or self.sport
        if desired_sport:
            filtered = [w for w in candidates if w.get('sport') == desired_sport]
            if filtered:
                candidates = filtered
            else:
                if strict_sport:
                    if allow_cross_training_recovery and desired_sport == 'running':
                        recovery_candidates = [
                            w for w in self.library
                            if w.get('sport') == 'cycling' and w.get('type') == 'active_recovery'
                        ]
                        if recovery_candidates:
                            candidates = recovery_candidates
                            logger.info("No running workout found, using cycling recovery fallback.")
                        else:
                            logger.info("No strict-sport workout found and no recovery fallback available.")
                            return None
                    else:
                        logger.info(f"No workout found for strict sport {desired_sport}.")
                        return None
                else:
                    logger.info(f"No workout found for sport {desired_sport}, falling back to all.")
        
        # 2. Filtre par type
        if target_type:
            filtered = [w for w in candidates if w.get('type') == target_type]
            if filtered:
                candidates = filtered
            else:
               logger.info(f"No workout found for type {target_type}, falling back to all.")
        
        # 3. Recherche du plus proche voisin (Nearest Neighbor) sur le TSS
        best_workout = None
        min_diff = float('inf')
        
        for workout in candidates:
            diff = abs(workout['tss'] - target_tss)
            if diff < min_diff:
                min_diff = diff
                best_workout = workout
                
        # 3. Adaptation dynamique (Simple : Scaling de durée si nécessaire, pas implémenté ici pour rester safe)
        if best_workout:
            return {
                "selected_workout": best_workout,
                "target_tss": target_tss,
                "predicted_tss": best_workout['tss'],
                "diff": min_diff
            }
            
        return None

    def select_random_workout(self, sport: Optional[str] = None, workout_type: Optional[str] = None) -> Optional[Dict[str, Any]]:
        candidates = self.library
        if sport:
            candidates = [w for w in candidates if w.get('sport') == sport]
        if workout_type:
            candidates = [w for w in candidates if w.get('type') == workout_type]
        if not candidates:
            return None
        selected = random.choice(candidates)
        return {
            "selected_workout": selected,
            "target_tss": selected.get('tss', 0),
            "predicted_tss": selected.get('tss', 0),
            "diff": 0,
        }

if __name__ == "__main__":
    # Test
    selector = WorkoutSelector()
    print("Test 1: Target 100 TSS, Threshold")
    res = selector.select_workout(100, "threshold")
    print(json.dumps(res, indent=2))
    
    print("\nTest 2: Target 50 TSS, Endurance")
    res = selector.select_workout(50, "endurance")
    print(json.dumps(res, indent=2))
