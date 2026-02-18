import pandas as pd
import numpy as np
import datetime

class ProjectionEngine:
    """
    Module de projection de la condition physique (PMC Forecast).
    Basé sur le modèle impulsion-réponse de Banister.
    """

    def __init__(self, ctl_span=42, atl_span=7):
        """
        Paramètres de décroissance (en jours).
        """
        self.ctl_alpha = 2 / (ctl_span + 1)
        self.atl_alpha = 2 / (atl_span + 1)

    def forecast_pmc(self, current_ctl, current_atl, daily_tss_plan):
        """
        Projette le CTL, ATL et TSB sur une période donnée.
        
        Paramètres :
        - current_ctl : Valeur actuelle du CTL
        - current_atl : Valeur actuelle de l'ATL
        - daily_tss_plan : Liste ou Series de TSS prévus par jour
        
        Retourne :
        - DataFrame avec les colonnes ['CTL', 'ATL', 'TSB']
        """
        ctl = current_ctl
        atl = current_atl
        
        results = []
        
        for tss in daily_tss_plan:
            # Formule de la Moyenne Mobile Exponentielle récursive
            # La nouvelle valeur est un mélange de la charge du jour et du passé
            ctl = (tss * self.ctl_alpha) + (ctl * (1 - self.ctl_alpha))
            atl = (tss * self.atl_alpha) + (atl * (1 - self.atl_alpha))
            tsb = ctl - atl
            
            results.append({
                'CTL': round(ctl, 2),
                'ATL': round(atl, 2),
                'TSB': round(tsb, 2)
            })
            
        return pd.DataFrame(results)

    def calculate_required_tss(self, current_ctl, target_ctl):
        """
        Calcule le TSS nécessaire aujourd'hui pour atteindre un CTL cible demain.
        C'est l'inversion de la formule du CTL :
        CTL_new = (TSS * alpha) + (CTL_old * (1 - alpha))
        => TSS = (CTL_new - CTL_old * (1 - alpha)) / alpha
        """
        required_tss = (target_ctl - current_ctl * (1 - self.ctl_alpha)) / self.ctl_alpha
        return max(0, float(required_tss))

    def prescribe_linear_path(self, current_ctl, target_ctl, days):
        """
        Génère un plan de TSS quotidien pour atteindre linéairement un CTL cible en N jours.
        """
        # On calcule les étapes de CTL intermédiaires
        ctl_path = np.linspace(current_ctl, target_ctl, days + 1)
        tss_plan = []
        
        temp_ctl = current_ctl
        for i in range(1, len(ctl_path)):
            next_ctl_target = ctl_path[i]
            tss = self.calculate_required_tss(temp_ctl, next_ctl_target)
            tss_plan.append(tss)
            # On met à jour le CTL simulé pour l'étape suivante
            temp_ctl = next_ctl_target
            
        return tss_plan

if __name__ == "__main__":
    # Scénario Inversion : Passer de 50 à 60 de CTL en 14 jours
    engine = ProjectionEngine()
    current_ctl = 50
    target_ctl = 60
    days = 14
    
    plan = engine.prescribe_linear_path(current_ctl, target_ctl, days)
    
    print(f"--- Prescription Banister Inversée ({days} jours) ---")
    print(f"Objectif : CTL {current_ctl} -> {target_ctl}")
    print(f"TSS du 1er jour : {plan[0]:.1f}")
    print(f"TSS du dernier jour : {plan[-1]:.1f}")
    print(f"TSS moyen : {np.mean(plan):.1f} / jour")
    
    # Vérification du TSB final (avec un ATL initial arbitraire de 60)
    final_pmc = engine.forecast_pmc(current_ctl, current_atl=60, daily_tss_plan=plan)
    print(f"Vérification CTL final : {final_pmc['CTL'].iloc[-1]}")
