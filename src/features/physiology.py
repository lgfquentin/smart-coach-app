import numpy as np
import pandas as pd

class PhysiologyEngine:
    """
    Module responsable du calcul des métriques physiologiques (NP, TSS, PMC).
    En tant qu'assistant 'enseignant', je détaille ici les formules classiques
    utilisées dans les logiciels de coaching (TrainingPeaks, GoldenCheetah).
    """

    def calculate_normalized_power(self, power_series):
        """
        Calcule la Puissance Normalisée (NP).
        La NP prend en compte le coût métabolique des pics d'efforts, 
        plus élevé qu'un effort constant de même moyenne.
        Formule :
        1. Moyenne mobile de 30 secondes.
        2. Élever chaque valeur à la puissance 4.
        3. Calculer la moyenne de ces valeurs.
        4. Prendre la racine quatrième de cette moyenne.
        """
        if power_series.empty or len(power_series) < 30:
            return power_series.mean() if not power_series.empty else 0
            
        rolling_30s = power_series.rolling(window=30).mean()
        # On ignore les NaN du début du rolling
        valid_p = rolling_30s.dropna()
        
        if valid_p.empty:
            return 0
            
        np_val = np.power(np.mean(np.power(valid_p, 4)), 0.25)
        return float(np_val)

    def calculate_tss(self, normalized_power, duration_sec, ftp):
        """
        Calcule le Training Stress Score (TSS).
        Le TSS quantifie la charge d'une séance par rapport au FTP (Seuil de Puissance).
        Formule : TSS = (sec * NP * IF) / (FTP * 3600) * 100
        où IF (Intensity Factor) = NP / FTP
        """
        if ftp <= 0:
            return 0
        
        intensity_factor = normalized_power / ftp
        tss = (duration_sec * normalized_power * intensity_factor) / (ftp * 3600) * 100
        return float(tss)

    def calculate_pmc(self, daily_load_series):
        """
        Calcule le Performance Management Chart (PMC).
        - CTL (Chronic Training Load) : 'Fitness'. Moyenne mobile exponentielle (EMWA) sur ~42 jours.
        - ATL (Acute Training Load) : 'Fatigue'. EMWA sur ~7 jours.
        - TSB (Training Stress Balance) : 'Forme' = CTL - ATL.
        
        Note : daily_load_series doit être une série triée par date, 
        une valeur par jour (le TSS total du jour).
        """
        # span=42 pour CTL, span=7 pour ATL
        # adjust=False car on veut la forme récursive classique du calcul
        ctl = daily_load_series.ewm(span=42, adjust=False).mean()
        atl = daily_load_series.ewm(span=7, adjust=False).mean()
        tsb = ctl - atl
        
        return pd.DataFrame({
            'CTL': ctl,
            'ATL': atl,
            'TSB': tsb
        }, index=daily_load_series.index)

    def calculate_trimp(self, heart_rate_series, duration_min, hr_rest, hr_max, gender='male'):
        """
        Calcule le TRIMP (Banister) pour les sports sans puissance (Foot, Running simple).
        C'est la métrique reine pour le multisport.
        """
        if heart_rate_series.empty:
            return 0
            
        avg_hr = heart_rate_series.mean()
        hrr = (avg_hr - hr_rest) / (hr_max - hr_rest)
        
        # Facteur de pondération (Y)
        b = 1.92 if gender == 'male' else 1.67
        y = 0.64 * np.exp(b * hrr)
        
        return duration_min * hrr * y

    def pace_to_ms(self, minutes, seconds):
        """Convertit une allure (ex: 4'27") en m/s"""
        if minutes == 0 and seconds == 0:
            return 0
        total_seconds_per_km = (minutes * 60) + seconds
        return 1000 / total_seconds_per_km

    def calculate_universal_load(self, df, sport, user_profile):
        """
        Calcul intelligent de la charge selon le sport.
        Renvoie une valeur compatible (TSS-like).
        """
        # Calcul robuste de la durée via timestamps
        if 'timestamp' in df.columns and len(df) > 1:
            duration_sec = (df['timestamp'].iloc[-1] - df['timestamp'].iloc[0]).total_seconds()
        else:
            duration_sec = len(df) # Fallback si pas de timestamp (ou index temporel)
            
        # Si df a un index datetime et pas de colonne timestamp
        if isinstance(df.index, pd.DatetimeIndex) and 'timestamp' not in df.columns:
             # Si l'index est temporel, on peut l'utiliser
             duration_sec = (df.index[-1] - df.index[0]).total_seconds()

        # Sécurité pour éviter division par zero
        if duration_sec <= 0:
            duration_sec = len(df)

        duration_min = duration_sec / 60
        
        # 1. CYCLISME (Priorité Puissance)
        if sport in ['cycling', 'virtual_cycling'] and 'power' in df.columns:
            np_val = self.calculate_normalized_power(df['power'])
            if np_val > 0:
                return self.calculate_tss(np_val, duration_sec, user_profile['ftp'])
        
        # 2. RUNNING (Priorité Allure Ajustée GAP -> Sinon Cardio)
        if sport in ['running', 'trail_running']:
            # On utilise le rTSS (Running TSS)
            # Formule simplifiée : rTSS = (duration_sec * GAP * IF) / (ThresholdPace * 3600) * 100
            
            # Gestion du Seuil (allure au seuil)
            # Si le profil contient 'threshold_pace_min' et 'threshold_pace_sec', on convertit
            if 'threshold_pace_min' in user_profile:
                threshold_speed = self.pace_to_ms(user_profile['threshold_pace_min'], user_profile.get('threshold_pace_sec', 0))
            else:
                threshold_speed = user_profile.get('threshold_speed', 3.75) # Fallback ~4'30"/km
            
            # On utilise le GAP (Grade Adjusted Pace) si disponible, sinon la vitesse brute
            speed_series = df['gap_speed'] if 'gap_speed' in df.columns else df['speed']
            avg_speed = speed_series.mean()
            
            if avg_speed > 0 and threshold_speed > 0:
                intensity_factor = avg_speed / threshold_speed
                rtss = (duration_sec * avg_speed * intensity_factor) / (threshold_speed * 3600) * 100
                return float(rtss)
        
        # 3. FOOTBALL & AUTRES (Priorité Cardio - TRIMP)
        # Le foot est trop irrégulier pour la vitesse moyenne. Le cardio est la seule vérité.
        if 'heart_rate' in df.columns:
            # On convertit le TRIMP en échelle TSS (1 TRIMP approx 1 TSS, mais souvent on multiplie par un facteur)
            trimp = self.calculate_trimp(
                df['heart_rate'], 
                duration_min, 
                user_profile['hr_rest'], 
                user_profile['hr_max']
            )
            return trimp
            
        # 4. Fallback (RPE x Durée si aucune donnée capteur)
        return duration_min * 0.5 # Charge arbitraire faible

    def split_metabolic_mechanical_load(
        self,
        total_load,
        sport,
        intensity_type=None,
        mechanical_factor=None,
        confidence=None,
        conservative_mode=False,
    ):
        """
        Split total load into metabolic and mechanical components.
        Running generally induces more mechanical stress at equal metabolic load.
        """
        total = max(0.0, float(total_load or 0.0))
        confidence = 0.0 if confidence is None else float(confidence)

        if sport in ['running', 'trail_running']:
            mech_factor = float(mechanical_factor) if mechanical_factor is not None else 1.05
            if intensity_type in {'threshold', 'vo2max'}:
                mech_factor += 0.10
            elif intensity_type == 'active_recovery':
                mech_factor -= 0.08

            if conservative_mode or confidence < 0.55:
                mech_factor += 0.08

            mech_factor = float(np.clip(mech_factor, 0.85, 1.45))
            return {
                'metabolic_load': total,
                'mechanical_load': total * mech_factor,
            }

        if sport in ['cycling', 'virtual_cycling']:
            mech_factor = 0.75
            if intensity_type in {'threshold', 'vo2max'}:
                mech_factor = 0.85
            return {
                'metabolic_load': total,
                'mechanical_load': total * mech_factor,
            }

        return {
            'metabolic_load': total,
            'mechanical_load': total,
        }
        
if __name__ == "__main__":
    # Test rapide
    engine = PhysiologyEngine()
    test_power = pd.Series([200] * 3600) # 1 heure à 200W constant
    np_val = engine.calculate_normalized_power(test_power)
    tss_val = engine.calculate_tss(np_val, 3600, 200)
    
    print(f"NP : {np_val:.2f} W (Attendu: 200.00)")
    print(f"TSS : {tss_val:.2f} (Attendu: 100.00)")
