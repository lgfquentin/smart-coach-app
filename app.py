import streamlit as st
import strava_manager
import ai_coach
import os

st.set_page_config(page_title="Coach IA", layout="wide")

st.title("⚽🚴 Coach IA : Dashboard")

# Vérification rapide du .env
if "TA_CLE" in os.getenv("GOOGLE_API_KEY", "TA_CLE"):
    st.error("⚠️ ATTENTION : Tu dois configurer tes clés API dans le fichier .env !")

col1, col2 = st.columns([1, 2])

with col1:
    st.header("1. Tes Inputs")
    match_day = st.selectbox("Prochain Match :", ["Samedi", "Dimanche", "Pas de match"])
    pain_level = st.slider("Douleur Genou (0-10)", 0, 10, 0)
    rpe = st.slider("Fatigue (RPE)", 0, 10, 5)
    
    if st.button("🔄 Check Strava"):
        with st.spinner("Connexion..."):
            data = strava_manager.get_last_activity()
            if data and "error" not in data:
                st.session_state['strava'] = data
                st.success("Données reçues !")
            else:
                st.error(data.get("error", "Erreur inconnue"))

    if 'strava' in st.session_state:
        d = st.session_state['strava']
        st.info(f"🏃 {d.get('type')} | {d.get('distance_km')}km")

with col2:
    st.header("2. Le Plan du Coach")
    if st.button("Générer le plan", type="primary"):
        strava_data = st.session_state.get('strava', {})
        inputs = {"match_day": match_day, "pain_level": pain_level, "rpe": rpe}
        
        with st.spinner("Analyse en cours..."):
            res = ai_coach.get_coaching_advice(strava_data, inputs)
            st.markdown(res)
