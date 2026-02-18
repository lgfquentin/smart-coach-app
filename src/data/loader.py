import fitdecode
import pandas as pd
import numpy as np
import logging

# Configure logging to help with debugging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

class FitLoader:
    """
    Module responsable du chargement et du pré-traitement des fichiers .fit.
    Utilise fitdecode pour une meilleure gestion de la mémoire par rapport à fitparse.
    """
    
    def __init__(self, file_path):
        self.file_path = file_path
        self.metadata = {}

    def get_metadata(self):
        """
        Extrait les informations de session (sport, start_time) du fichier.
        """
        if self.metadata:
            return self.metadata

        try:
            with fitdecode.FitReader(self.file_path) as fit:
                for frame in fit:
                    if frame.frame_type == fitdecode.FIT_FRAME_DATA:
                        if frame.name == 'session':
                            self.metadata['sport'] = frame.get_value('sport', fallback=self.metadata.get('sport', 'unknown'))
                            self.metadata['sub_sport'] = frame.get_value('sub_sport', fallback=self.metadata.get('sub_sport', 'unknown'))
                            self.metadata['start_time'] = frame.get_value('start_time', fallback=self.metadata.get('start_time'))
                            self.metadata['total_calories'] = frame.get_value('total_calories', fallback=self.metadata.get('total_calories', 0))
                            self.metadata['total_ascent'] = frame.get_value('total_ascent', fallback=self.metadata.get('total_ascent', 0))
                            
                            # Extraction sécurisée de la position
                            def sc_to_deg(sc):
                                return sc * (180.0 / 2**31) if sc is not None else None

                            lat = None
                            for field in ['avg_latitude', 'start_position_lat', 'end_position_lat']:
                                if frame.has_field(field):
                                    lat = frame.get_value(field)
                                    break
                            
                            lon = None
                            for field in ['avg_longitude', 'start_position_long', 'end_position_long']:
                                if frame.has_field(field):
                                    lon = frame.get_value(field)
                                    break
                            
                            if lat is not None: self.metadata['latitude'] = sc_to_deg(lat)
                            if lon is not None: self.metadata['longitude'] = sc_to_deg(lon)
                        
                        elif frame.name == 'file_id':
                            file_type = frame.get_value('type')
                            if 'sport' not in self.metadata or self.metadata['sport'] == 'unknown':
                                if file_type in [32, 'monitoring_b', 'wellness']:
                                    self.metadata['sport'] = 'wellness'
                                elif file_type in [44, 'metrics']:
                                    self.metadata['sport'] = 'metrics'
                        
                        # Si on n'a toujours pas de position, on cherche dans le premier record valide
                        if frame.name == 'record' and (not self.metadata.get('latitude') or not self.metadata.get('longitude')):
                            if frame.has_field('position_lat') and frame.has_field('position_long'):
                                lat = frame.get_value('position_lat')
                                lon = frame.get_value('position_long')
                                if lat is not None and lon is not None:
                                    def sc_to_deg(sc):
                                        return sc * (180.0 / 2**31) if sc else None
                                    self.metadata['latitude'] = sc_to_deg(lat)
                                    self.metadata['longitude'] = sc_to_deg(lon)
        except Exception as e:
            logger.error(f"Erreur lors de l'extraction des métadonnées : {e}")
        
        return self.metadata

    def parse_records(self):
        """
        Lit les messages de type 'record' ou 'monitoring' (Wellness) du fichier FIT.
        """
        data = []
        logger.info(f"Début du parsing de {self.file_path}")
        
        try:
            with fitdecode.FitReader(self.file_path) as fit:
                for frame in fit:
                    if frame.frame_type == fitdecode.FIT_FRAME_DATA:
                        # Cas 1 : Activité standard (record)
                        if frame.name == 'record':
                            fields = ['timestamp', 'heart_rate', 'power', 'speed', 'cadence', 'altitude', 'temperature', 'distance']
                            record_dict = self._extract_fields(frame, fields)
                            if record_dict:
                                data.append(record_dict)
                        # Cas 2 : Wellness/Garmin Health (monitoring)
                        elif frame.name == 'monitoring':
                            fields = ['timestamp', 'heart_rate', 'steps', 'distance', 'active_time', 'temperature', 'active_calories']
                            record_dict = self._extract_fields(frame, fields)
                            if record_dict:
                                data.append(record_dict)
        
        except Exception as e:
            logger.error(f"Erreur lors du parsing : {e}")
            return pd.DataFrame()

        if not data:
            logger.warning(f"Aucune donnée (record/monitoring) trouvée dans {self.file_path}")
            return pd.DataFrame()

        df = pd.DataFrame(data)
        return self._clean_and_resample(df)

    def _extract_fields(self, frame, target_fields):
        """Helper pour extraire les champs d'un frame."""
        res = {}
        for field in target_fields:
            if frame.has_field(field):
                res[field] = frame.get_value(field)
        return res if res else None

    def _clean_and_resample(self, df):
        """
        Nettoyage et ré-échantillonnage à 1Hz.
        Gère les doublons de timestamps fréquents dans les fichiers Wellness.
        """
        # Conversion du timestamp en index temporel
        df['timestamp'] = pd.to_datetime(df['timestamp'])
        
        # Agrégation des doublons (moyenne pour le cardio, sum pour les pas si présent)
        # On groupe par seconde pour éviter les erreurs de reindex
        df = df.groupby('timestamp').mean()

        # Ré-échantillonnage à 1 seconde (1Hz)
        df = df.resample('1s').ffill()
        
        # Gestion des artefacts de puissance (souvent des zeros qui sont des erreurs de capteur)
        # Note : En vélo, 0 watt est possible. Ici on choisit d'interpoler si on suspecte une perte de signal.
        # Pour cet exemple pédagogique, on reste simple :
        if 'power' in df.columns:
            df.loc[df['power'] > 2500, 'power'] = np.nan
            df.loc[df['power'] > 2500, 'power'] = np.nan
            df['power'] = df['power'].interpolate().fillna(0)
        
        # Calcul du GAP pour le running
        df = self._calculate_gap(df)
            
        return df.reset_index()

    def calculate_elevation_gain(self, df):
        """
        Calcule le dénivelé positif cumulé (D+) à partir du stream d'altitude.
        """
        if 'altitude' not in df.columns or df['altitude'].isnull().all():
            return 0
            
        # Lissage léger pour éviter le bruit GPS
        alt = df['altitude'].rolling(window=10).mean().fillna(method='bfill')
        
        # Différences positives uniquement
        diffs = alt.diff()
        gain = diffs[diffs > 0].sum()
        
        # Filtre minimal (on ignore les gains < 10m sur une séance entière si c'est du bruit)
        return float(gain)

    def _calculate_gap(self, df):
        """
        Calcule le Gradient Adjusted Pace (GAP) selon la formule de Minetti (2002).
        Ajoute les colonnes 'slope' et 'gap_speed' au DataFrame.
        """
        if 'altitude' not in df.columns or 'distance' not in df.columns or 'speed' not in df.columns:
            return df
            
        # 1. Calcul de la Pente (Slope) = d_alt / d_dist
        # On lisse fortement (45s) pour éviter les pics absurdes du GPS
        df['smooth_alt'] = df['altitude'].rolling(window=45, center=True).mean()
        df['d_alt'] = df['smooth_alt'].diff()
        df['d_dist'] = df['distance'].diff()
        
        # On évite la division par zéro
        df['slope'] = df['d_alt'] / df['d_dist'].replace(0, np.nan)
        
        # Lissage supplémentaire de la Pente (Crucial pour réduire le bruit)
        df['slope'] = df['slope'].rolling(window=5, center=True).mean()
        
        # On cape la pente à +/- 45% (scénarios extrêmes ou erreurs)
        df['slope'] = df['slope'].clip(-0.45, 0.45).fillna(0)
        
        # Filtre : Si on est quasi à l'arrêt, la pente ne veut rien dire
        if 'speed' in df.columns:
             df.loc[df['speed'] < 0.5, 'slope'] = 0

        # 2. Formule de Minetti pour le Coût Énergétique (J/kg/m)
        # C = 155.4*i^5 - 30.4*i^4 - 43.3*i^3 + 46.3*i^2 + 19.5*i + 3.6
        i = df['slope']
        cost = 155.4 * i**5 - 30.4 * i**4 - 43.3 * i**3 + 46.3 * i**2 + 19.5 * i + 3.6
        
        # Coût sur le plat (i=0) => 3.6 J/kg/m
        flat_cost = 3.6
        
        # Facteur GAP
        gap_factor = cost / flat_cost
        
        # 3. Calcul du GAP Speed
        # Si on descend trop fort, le coût diminue, donc la vitesse équivalente est plus FAIBLE que la vitesse réelle
        # Si on monte, le coût augmente, la vitesse équivalente est plus ÉLEVÉE
        df['gap_speed'] = df['speed'] * gap_factor
        
        return df

if __name__ == "__main__":
    # Test rapide si lancé directement
    import sys
    if len(sys.argv) > 1:
        loader = FitLoader(sys.argv[1])
        df_result = loader.parse_records()
        print(df_result.head())
        print(f"Nombre de points : {len(df_result)}")
