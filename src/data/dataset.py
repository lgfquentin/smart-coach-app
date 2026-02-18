import os
import pandas as pd
import numpy as np
import logging
from src.data.loader import FitLoader
from src.features.physiology import PhysiologyEngine
from src.data.weather import WeatherProvider

logger = logging.getLogger(__name__)

SPORT_GROUPS = {
    'running_based': ['running', 'football', 'trail_running', 'training'],
    'cycling_based': ['cycling', 'virtual_cycling']
}

class DatasetProcessor:
    """
    Gère le chargement, le traitement et l'enrichissement d'un dataset complet de fichiers FIT.
    """
    
    def __init__(self, folder_path):
        self.folder_path = folder_path
        self.physio_engine = PhysiologyEngine()
        self.weather_provider = WeatherProvider()
        
        # Profil par défaut (à externaliser plus tard)
        # 4'27" au seuil (~3.74 m/s)
        self.user_profile = {
            'ftp': 220, 
            'hr_rest': 50, 
            'hr_max': 196, 
            'threshold_pace_min': 4,
            'threshold_pace_sec': 27
        }

    def load_and_process(self):
        """
        Parcourt le dossier, extrait les données, calcule la charge et enrichit avec la météo.
        Retourne un DataFrame global.
        """
        if not os.path.exists(self.folder_path):
            logger.error(f"Dossier introuvable : {self.folder_path}")
            return pd.DataFrame()

        logger.info(f"📂 Chargement du dataset depuis : {self.folder_path}")
        
        files = [f for f in os.listdir(self.folder_path) if f.endswith('.fit')]
        logger.info(f"   {len(files)} fichiers trouvés.")
        
        summary_list = []
        
        for file in files:
            path = os.path.join(self.folder_path, file)
            try:
                row = self._process_single_file(path)
                if row:
                    row['filename'] = file
                    summary_list.append(row)
            except Exception as e:
                logger.warning(f"   Erreur sur {file}: {e}")

        df_summary = pd.DataFrame(summary_list)
        if df_summary.empty:
            logger.warning("   Aucune donnée valide extraite.")
            return pd.DataFrame()

        # Enrichissement Météo (Batch)
        logger.info("🌤️ Enrichissement Météo (Open-Meteo)...")
        try:
            df_summary = self.weather_provider.enrich_summary(df_summary)
        except Exception as e:
            logger.error(f"   Erreur météo : {e}")
            
        # ---------------------------------------------------------
        # CALCUL DU PMC (Performance Management Chart)
        # ---------------------------------------------------------
        logger.info("📈 Calcul de la Forme (TSB)...")
        # On assure le tri chrono
        df_summary['date'] = pd.to_datetime(df_summary['date'])
        df_summary = df_summary.sort_values('date')
        
        # On redescend au niveau journalier pour le calcul (Somme des Load par jour)
        daily_loads = df_summary.set_index('date').resample('D')['training_load'].sum().fillna(0)
        
        # CORRECTION : On remplit les trous (jours sans entraînement) avec 0 
        # pour que la décroissance (decay) de CTL/ATL se fasse correctement
        if not daily_loads.empty:
            all_days = pd.date_range(start=daily_loads.index.min(), end=daily_loads.index.max(), freq='D')
            daily_loads_full = daily_loads.reindex(all_days, fill_value=0)
        else:
            daily_loads_full = daily_loads

        # Calcul du graph (CTL, ATL, TSB) sur la série complète
        pmc = self.physio_engine.calculate_pmc(daily_loads_full)
        
        # IMPORTANT : Le TSB du jour J est calculé avec les charges jusqu'à J-1
        # Donc shift(1). Sinon on prédit avec la fatigue de la séance future !
        pmc['TSB_yesterday'] = pmc['TSB'].shift(1)
        pmc['ATL_yesterday'] = pmc['ATL'].shift(1)
        pmc['CTL_yesterday'] = pmc['CTL'].shift(1)

        # On réinjecte dans le DataFrame session (Join par date)
        # On normalise la date des sessions à minuit pour le merge
        df_summary['day_date'] = df_summary['date'].dt.floor('D')
        
        # Merge left
        df_summary = df_summary.merge(
            pmc[['TSB_yesterday', 'ATL_yesterday', 'CTL_yesterday']], 
            left_on='day_date', 
            right_index=True, 
            how='left'
        )
        
        # Renommage plus clean pour le ML
        df_summary.rename(columns={
            'TSB_yesterday': 'tsb',
            'ATL_yesterday': 'atl',
            'CTL_yesterday': 'ctl'
        }, inplace=True)
        
        # Clean up
        df_summary.drop(columns=['day_date'], inplace=True)
            
        return df_summary

    def _process_single_file(self, file_path):
        """
        Traite un fichier individuel : Loader -> Physio -> Dict
        """
        loader = FitLoader(file_path)
        
        # 1. Métadonnées
        meta = loader.get_metadata()
        if not meta or meta.get('sport') == 'unknown':
            return None
            
        # 2. Streams (Data Points)
        df_stream = loader.parse_records()
        if df_stream.empty:
            return None

        # Fallback D+
        if 'total_ascent' not in meta or meta['total_ascent'] == 0:
            meta['total_ascent'] = loader.calculate_elevation_gain(df_stream)
            
        # 3. Calculs Physio (Charge Universelle)
        load = self.physio_engine.calculate_universal_load(df_stream, meta['sport'], self.user_profile)
        
        # Calcul de la durée (nécessaire pour le row)
        # On utilise la même logique que dans PhysioEngine pour la cohérence
        if 'timestamp' in df_stream.columns and len(df_stream) > 1:
            duration_min = (df_stream['timestamp'].iloc[-1] - df_stream['timestamp'].iloc[0]).total_seconds() / 60
        else:
            duration_min = len(df_stream) / 60
        
        # Calcul Normalized GAP (Utilisation de la formule NP appliquée à la vitesse)
        normalized_gap = np.nan
        if 'gap_speed' in df_stream.columns:
            # On convertit en km/h pour la lisibilité
            gap_series = df_stream['gap_speed'] * 3.6
            normalized_gap = self.physio_engine.calculate_normalized_power(gap_series)

        # 4. Construction de la ligne résumé
        row = {
            'date': meta.get('start_time'),
            'sport': meta.get('sport'),
            'sub_sport': meta.get('sub_sport', 'generic'),
            'duration_min': duration_min,
            'avg_hr': df_stream['heart_rate'].mean() if 'heart_rate' in df_stream.columns else np.nan,
            'avg_cadence': df_stream['cadence'].mean() if 'cadence' in df_stream.columns else 0,
            'speed_kmh': df_stream['speed'].mean() * 3.6 if 'speed' in df_stream.columns else np.nan,
            'normalized_gap': normalized_gap,
            'training_load': load,
            'latitude': meta.get('latitude'),
            'longitude': meta.get('longitude'),
            'elevation_gain': meta.get('total_ascent', 0),
            'hr_rest': self.user_profile['hr_rest'],
            'hr_max': self.user_profile['hr_max']
        }
        
        # Assignation du groupe de sport
        if row['sport'] in SPORT_GROUPS['running_based']:
            row['sport_group'] = 'running_based'
        elif row['sport'] in SPORT_GROUPS['cycling_based']:
            row['sport_group'] = 'cycling_based'
        else:
            row['sport_group'] = 'generic'
            
        return row
