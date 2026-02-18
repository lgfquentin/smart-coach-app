import pandas as pd
import requests
import logging
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

class WeatherProvider:
    """
    Module pour récupérer les données météo historiques via l'API Open-Meteo.
    Utilise la latitude, longitude et la date pour enrichir les activités.
    """
    
    BASE_URL = "https://archive-api.open-meteo.com/v1/archive"

    def get_weather_for_activity(self, lat, lon, date_str):
        """
        Récupère la météo pour un point GPS et un jour précis.
        date_str format: 'YYYY-MM-DD'
        """
        if not lat or not lon or not date_str:
            return {}

        params = {
            "latitude": lat,
            "longitude": lon,
            "start_date": date_str,
            "end_date": date_str,
            "hourly": "temperature_2m,relative_humidity_2m,wind_speed_10m,precipitation",
            "timezone": "auto"
        }

        try:
            response = requests.get(self.BASE_URL, params=params, timeout=10)
            response.raise_for_status()
            data = response.json()
            
            if "hourly" not in data:
                return {}

            # On renvoie la moyenne de la journée ou des données spécifiques
            # Pour l'IA, on va extraire les valeurs moyennes pour simplifier le summary
            hourly = data["hourly"]
            weather_summary = {
                "temp_avg": round(sum(hourly["temperature_2m"]) / len(hourly["temperature_2m"]), 1),
                "humidity_avg": round(sum(hourly["relative_humidity_2m"]) / len(hourly["relative_humidity_2m"]), 0),
                "wind_speed_avg": round(sum(hourly["wind_speed_10m"]) / len(hourly["wind_speed_10m"]), 1),
                "precipitation_total": sum(hourly["precipitation"])
            }
            return weather_summary

        except Exception as e:
            logger.error(f"Erreur lors de la récupération météo : {e}")
            return {}

    def enrich_summary(self, df_summary):
        """
        Enrichit un DataFrame de résumé d'activités avec les données météo.
        """
        if df_summary.empty or 'latitude' not in df_summary.columns:
            return df_summary

        weather_results = []
        gps_count = 0
        for index, row in df_summary.iterrows():
            if pd.isna(row['latitude']) or pd.isna(row['longitude']):
                weather_results.append({})
                continue
                
            gps_count += 1
            # Formatage de la date pour l'API
            date_obj = pd.to_datetime(row['date'])
            date_str = date_obj.strftime('%Y-%m-%d')
            
            weather = self.get_weather_for_activity(row['latitude'], row['longitude'], date_str)
            weather_results.append(weather)
            
        print(f"      [MÉTÉO] {gps_count}/{len(df_summary)} activités avec GPS traitées.")
        df_weather = pd.DataFrame(weather_results)
        # On s'assure que les colonnes existent
        for col in ["temp_avg", "humidity_avg", "wind_speed_avg", "precipitation_total"]:
            if col not in df_weather.columns:
                df_weather[col] = pd.NA
                
        return pd.concat([df_summary.reset_index(drop=True), df_weather], axis=1)

if __name__ == "__main__":
    # Test rapide
    provider = WeatherProvider()
    # Coordonnées approximatives de Lyon (Quentin)
    test_lat, test_lon = 45.76, 4.83
    test_date = "2026-01-20"
    
    result = provider.get_weather_for_activity(test_lat, test_lon, test_date)
    print(f"Météo Lyon le {test_date} : {result}")
