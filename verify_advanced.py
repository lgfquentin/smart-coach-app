import pandas as pd
import numpy as np
from src.features.imputation import PowerEstimator
from src.features.projection import ProjectionEngine

def verify_imputation():
    print("=== 1. VERIFICATION DE L'IMPUTATION (Watts) ===")
    df_pro = pd.DataFrame({
        'speed_kmh': [25.0, 12.0, 40.0], # Plat, Montee, Descente
        'altitude': [100.0, 100.2, 100.2], # Gain de 0.2m en 1s a 12km/h (6% de pente)
    })
    
    estimator = PowerEstimator(weight_kg=80) 
    watts = estimator.estimate_from_physics(df_pro)
    
    cases = ["Plat (25km/h)", "Montee 6% (12km/h)", "Descente (40km/h)"]
    for i, case in enumerate(cases):
        print(f"{case:20} -> {watts.iloc[i]:.1f} W estimes")
    print("-" * 40)

def verify_projection():
    print("\n=== 2. VERIFICATION DE LA PROJECTION (Forme) ===")
    engine = ProjectionEngine()
    
    # Situation : On est en plein entrainement, on veut etre pret pour une course dans 21 jours
    # Etat actuel : Fitness (CTL) eleve mais Fatigue (ATL) elevee
    curr_ctl, curr_atl = 65, 85
    print(f"Etat actuel : CTL={curr_ctl}, ATL={curr_atl}, TSB={curr_ctl-curr_atl}")
    
    # Scenario A : On continue a s'entrainer dur (100 TSS/jour)
    plan_hard = [100] * 21
    forecast_hard = engine.forecast_pmc(curr_ctl, curr_atl, plan_hard)
    
    # Scenario B : Affutage classique (reduction progressive de la charge)
    # Reduce from ~80 TSS down to ~30 TSS linearly over 21 days
    plan_taper = [max(30, 80 - (50 * i / 20)) for i in range(21)]
    forecast_taper = engine.forecast_pmc(curr_ctl, curr_atl, plan_taper)
    
    print(f"Projection dans 21 jours :")
    print(f" - Continuer dur  -> TSB final : {forecast_hard['TSB'].iloc[-1]:.1f} (Risque de surentrainement)")
    print(f" - Avec affutage   -> TSB final : {forecast_taper['TSB'].iloc[-1]:.1f} (Pret pour la course !)")
    print("-" * 40)

if __name__ == "__main__":
    verify_imputation()
    verify_projection()
