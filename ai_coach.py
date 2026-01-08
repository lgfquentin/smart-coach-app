import os
import streamlit as st
import google.generativeai as genai
from dotenv import load_dotenv

load_dotenv()

@st.cache_data(show_spinner=False)
def get_coaching_advice(strava_data, user_inputs):
    api_key = os.getenv("GOOGLE_API_KEY")
    if not api_key or "TA_CLE" in api_key:
        return "⚠️ Erreur : Clé API Google manquante dans le fichier .env"

    genai.configure(api_key=api_key)
    
    SYSTEM_PROMPT = """
    Tu es un préparateur physique d'élite (Foot + Vélo).
    Ton athlète est fragile (tendon rotulien).
    Priorité 1: Foot (Explosivité). Priorité 2: Vélo (Endurance).
    """
    
    model = genai.GenerativeModel('gemini-1.5-flash', system_instruction=SYSTEM_PROMPT)
    
    user_message = f"""
    CONTEXTE :
    - Match : {user_inputs['match_day']}
    - Douleur Genou : {user_inputs['pain_level']}/10
    - RPE : {user_inputs['rpe']}/10
    
    DONNÉES STRAVA (Dernière séance) :
    - Type : {strava_data.get('type', 'Repos')}
    - Distance : {strava_data.get('distance_km', 0)} km
    - Cardio : {strava_data.get('average_heartrate', 'N/A')} bpm
    
    TÂCHE :
    Donne le plan pour DEMAIN en Markdown (Séance détaillée + Nutrition).
    """
    
    try:
        response = model.generate_content(user_message)
        return response.text
    except Exception as e:
        return f"Erreur Gemini : {str(e)}"
