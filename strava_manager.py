import os
import streamlit as st
from stravalib.client import Client
from dotenv import load_dotenv

load_dotenv()

def get_strava_client():
    try:
        client = Client()
        # Échange du refresh token contre un access token
        refresh_response = client.refresh_access_token(
            client_id=os.getenv('STRAVA_CLIENT_ID'),
            client_secret=os.getenv('STRAVA_CLIENT_SECRET'),
            refresh_token=os.getenv('STRAVA_REFRESH_TOKEN')
        )
        client.access_token = refresh_response['access_token']
        return client
    except Exception as e:
        return None

@st.cache_data(ttl=300, show_spinner=False)
def get_last_activity():
    client = get_strava_client()
    if not client:
        return {"error": "Échec connexion Strava (Vérifie .env)"}
        
    try:
        activities = list(client.get_activities(limit=1))
        if not activities:
            return None
            
        activity = activities[0]
        
        # Extraction sécurisée des données
        return {
            "name": activity.name,
            "type": activity.type,
            "distance_km": round(float(activity.distance) / 1000, 2),
            "moving_time_min": int(activity.moving_time.seconds / 60),
            "average_heartrate": getattr(activity, 'average_heartrate', 'N/A'),
            "average_watts": getattr(activity, 'average_watts', 'N/A'),
            "date": activity.start_date_local.strftime("%Y-%m-%d")
        }
    except Exception as e:
        return {"error": str(e)}
