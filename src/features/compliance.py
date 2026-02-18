import logging
from datetime import date, timedelta
from typing import Optional, Dict

logger = logging.getLogger(__name__)

class ComplianceMonitor:
    """
    Moniteur de conformité.
    Compare la charge réalisée (Daily Metrics) vs le Plan Prévu.
    Déclenche des alertes ou des demandes de re-planification.
    """
    
    def __init__(self, db_client):
        self.db = db_client
        # Seuils de tolérance (TSS)
        self.TOLERANCE_GREEN = 10  # +/- 10 TSS : OK
        self.TOLERANCE_ORANGE = 25 # +/- 25 TSS : Attention
        # Au delà de 25 TSS d'écart, c'est Rouge -> Re-planification

    def check_compliance(self, user_id: str, check_date: date) -> Dict:
        """
        Vérifie la conformité pour un jour donné.
        """
        with self.db.get_connection() as conn:
            # 1. Récupérer le Réalisé
            realized = conn.execute(
                "SELECT load_total FROM daily_metrics WHERE user_id = %s AND date = %s",
                (user_id, check_date)
            ).fetchone()
            
            # 2. Récupérer le Prévu
            planned = conn.execute(
                "SELECT target_load, target_type FROM training_plans WHERE user_id = %s AND date = %s",
                (user_id, check_date)
            ).fetchone()
            
        realized_load = float(realized['load_total']) if realized else 0.0
        planned_load = float(planned['target_load']) if planned else 0.0
        
        # Si aucun plan n'existait, on ne fait rien (ou on considère ça comme une journée libre)
        if not planned:
            return {'status': 'NO_PLAN', 'deviation': 0, 'action_required': False}

        delta = realized_load - planned_load
        abs_delta = abs(delta)
        
        result = {
            'date': check_date,
            'planned': planned_load,
            'realized': realized_load,
            'delta': delta,
            'status': 'GREEN',
            'action_required': False
        }
        
        if abs_delta <= self.TOLERANCE_GREEN:
            result['status'] = 'GREEN'
            result['msg'] = "Séance respectée !"
        elif abs_delta <= self.TOLERANCE_ORANGE:
            result['status'] = 'ORANGE'
            result['msg'] = "Léger écart, pas de re-planification immédiate."
        else:
            result['status'] = 'RED'
            result['msg'] = f"Écart critique ({delta:+.0f} TSS). Re-planification nécessaire."
            result['action_required'] = True
            
        # Update du compliance score en base
        self._update_plan_status(user_id, check_date, result)
        
        return result

    def _update_plan_status(self, user_id, date_obj, result):
        """Mise à jour du statut dans la DB."""
        # Score simple : 100 - abs(diff)%
        # Si prévu 100, fait 50 -> diff 50 -> score 50%
        # Si prévu 0, fait 50 -> diff 50 -> score 0%
        if result['planned'] > 0:
            score = max(0, 100 - (abs(result['delta']) / result['planned'] * 100))
        else:
            score = 0 if result['realized'] > 10 else 100 # Si repos respecté -> 100%
            
        with self.db.get_connection() as conn:
            conn.execute(
                """
                UPDATE training_plans 
                SET compliance_score = %s, is_completed = TRUE
                WHERE user_id = %s AND date = %s
                """,
                (score, user_id, date_obj)
            )

    def trigger_replanning_if_needed(self, user_id: str):
        """
        Vérifie les 3 derniers jours. Si 'RED' détecté, lance le GeneticPlanner.
        """
        today = date.today()
        # On regarde hier (aujourd'hui n'est pas fini)
        check_date = today - timedelta(days=1)
        
        status = self.check_compliance(user_id, check_date)
        
        if status['action_required']:
            logger.warning(f"[RE-PLAN] Déclenchement pour User {user_id} suite à écart du {check_date}")
            # TODO: Appeler GeneticPlanner ici
            return True
            
        return False
