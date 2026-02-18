import numpy as np
import pandas as pd
from sklearn.linear_model import LinearRegression

class PowerEstimator:
    """
    Module d'imputation des données de puissance (Watts).
    Permet d'estimer l'effort quand le capteur de puissance est absent.
    """

    def __init__(self, weight_kg=83, cda=0.35, crr=0.005):
        """
        Paramètres physiques par défaut :
        - weight_kg : Masse totale (athlète + équipement)
        - cda : Coefficient de traînée aérodynamique (Drag Area)
        - crr : Coefficient de résistance au roulement
        """
        self.weight = weight_kg
        self.cda = cda
        self.crr = crr
        self.rho = 1.225 # Densité de l'air (kg/m3)
        self.g = 9.81    # Gravité (m/s2)

    def estimate_from_physics(self, df):
        """
        Estimation basée sur la physique mécanique.
        P_tot = P_gravité + P_roulement + P_air
        
        Note : Cette méthode est excellente en montée mais sensible 
        au vent de face/dos car nous n'avons pas d'anémomètre.
        """
        # Conversion vitesse km/h -> m/s
        v = df['speed_kmh'] / 3.6 if 'speed_kmh' in df.columns else df['speed']
        
        # Calcul de la pente (grade)
        # On utilise le changement d'altitude / distance
        if 'altitude' in df.columns:
            dist_diff = v # distance parcourue en 1s (car échantillonné à 1Hz)
            alt_diff = df['altitude'].diff().fillna(0)
            grade = alt_diff / dist_diff.replace(0, 1)
            grade = grade.clip(-0.25, 0.25) # On borne à 25%
        else:
            grade = 0

        # 1. Puissance de pesanteur (Crucial en montée)
        # P_grav = m * g * grade * v
        p_grav = self.weight * self.g * grade * v
        
        # 2. Puissance de roulement (Dépend du pneu et du sol)
        # P_roll = m * g * Crr * v
        p_roll = self.weight * self.g * self.crr * v
        
        # 3. Puissance de traînée aérodynamique (Dépend de la vitesse au cube !)
        # P_air = 0.5 * rho * CdA * v^3
        p_air = 0.5 * self.rho * self.cda * (v**3)
        
        estimated_power = p_grav + p_roll + p_air
        
        # On ne peut pas avoir de puissance négative (sauf freinage, mais ignoré ici)
        return estimated_power.clip(lower=0)

    def estimate_from_heart_rate(self, df, profile_model=None):
        """
        Estimation basée sur la corrélation cardio-puissance.
        Utile quand les données GPS sont absentes ou imprécises (ex: Home Trainer).
        """
        if 'heart_rate' not in df.columns or profile_model is None:
            return None
            
        # On utilise un modèle pré-entraîné sur l'athlète
        # Power = beta * HR + intercept
        hr_data = df['heart_rate'].values.reshape(-1, 1)
        return profile_model.predict(hr_data)

class StatisticalImputer:
    """
    Module pour entraîner des modèles personnalisés par athlète.
    """
    def train_hr_power_model(self, df_with_both):
        """
        Entraîne une régression linéaire simple entre HR et Power.
        """
        valid = df_with_both.dropna(subset=['heart_rate', 'power'])
        if len(valid) < 100:
            return None
            
        model = LinearRegression()
        X = valid['heart_rate'].values.reshape(-1, 1)
        y = valid['power'].values
        model.fit(X, y)
        return model

if __name__ == "__main__":
    # Test pédagogique avec des données réalistes (échantillonnage 1Hz)
    df_test = pd.DataFrame({
        'speed_kmh': [30, 15, 45], # km/h
        'altitude': [100.0, 100.2, 100.1], # Données plus réalistes (0.2m de gain en 1s)
        'heart_rate': [140, 160, 130]
    })
    
    estimator = PowerEstimator()
    
    # Calcul manuel de la pente pour l'affichage (identique à l'interne)
    v_ms = df_test['speed_kmh'] / 3.6
    alt_diff = df_test['altitude'].diff().fillna(0)
    grades = (alt_diff / v_ms.replace(0, 1)) * 100 # en %
    
    powers = estimator.estimate_from_physics(df_test)
    
    print(f"{'Vitesse (km/h)':<15} | {'Pente (%)':<10} | {'Watts Estimes':<15}")
    print("-" * 45)
    for i in range(len(df_test)):
        print(f"{df_test['speed_kmh'][i]:<15} | {grades[i]:<10.1f} | {powers[i]:.1f} W")
