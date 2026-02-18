# 🛠️ Le Code du Data Pipeline : Analyse de A à Z

Voici la visite guidée du "moteur" de ton application. C'est le chemin que parcourt un fichier `.fit` depuis l'upload jusqu'à la base de données.

---

## 🏗️ Vue d'ensemble (Le Flow)

```mermaid
graph TD
    A[Upload API .fit] -->|shutil| B(Fichier Temporaire)
    B -->|FitLoader| C{Ingestion & Nettoyage}
    C -->|clean_and_resample| D[Streams 1Hz (Pandas)]
    D -->|PhysiologyEngine| E{Calcul Metrics}
    E -->|Moteur Physique| F[NP, TSS, Calories]
    D & F -->|DatabaseClient| G[(PostgreSQL)]
```

---

## 1. L'Entrée : `src/main.py`

Tout commence dans l'endpoint `/activities/upload`.
Pour ne pas bloquer l'utilisateur pendant les calculs, tu utilises `BackgroundTasks`.

```python
# src/main.py
@app.post("/activities/upload")
async def upload_activity(background_tasks: BackgroundTasks, ...):
    # 1. Sauvegarde rapide sur disque
    with open(temp_filename, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)

    # 2. On délègue le travail lourd à la fonction 'process_fit_file_task'
    background_tasks.add_task(process_fit_file_task, temp_filename, user_id, ...)
```

---

## 2. L'Extraction & Nettoyage : `src/data/loader.py`

C'est ici que le sale boulot est fait.

### A. Parsing (fitdecode)

Tu n'utilises pas `fitparse` (trop lent), mais `fitdecode`.
La fonction `parse_records` extrait champ par champ (timestamp, power, heart_rate, speed...).

### B. Le Nettoyage (La partie critique)

Le fichier brut est inexploitable (trous, fréquences variables).
Ta fonction `_clean_and_resample` fait 3 choses vitales :

1.  **Resampling 1Hz** :

    ```python
    df = df.resample('1s').ffill()
    ```

    _Pourquoi ?_ Pour calculer une "Moyenne Mobile sur 30s" (pour la NP), il faut absolument une donnée par seconde. Si ta montre saute 5 secondes, la moyenne serait fausse.

2.  **Interpolation des Puissances** :

    ```python
    df['power'] = df['power'].interpolate().fillna(0)
    ```

    Si le capteur de puissance décroche 2 secondes, on devine les valeurs manquantes (ligne droite entre les deux points connus) plutôt que de mettre 0.

3.  **Calcul du GAP (Gradient Adjusted Pace)** :
    Tu implémentes l'algorithme de **Minetti**.
    - Tu lisses la pente (`rolling(window=45)`).
    - Tu calcules le coût énergétique : `cost = 155.4 * i^5 ...`
    - Tu en déduis la "Vitesse Équivalente Plat" (`gap_speed`).

---

## 3. La Physiologie : `src/features/physiology.py`

Une fois les données propres (DataFrame Pandas), on calcule le "coût" pour le corps.

### A. La Puissance Normalisée (NP)

C'est le calcul le plus important pour le vélo.

```python
rolling_30s = power_series.rolling(window=30).mean()
np_val = np.power(np.mean(np.power(valid_p, 4)), 0.25)
```

_L'idée_ : Un effort irrégulier (300W puis 100W) est beaucoup plus fatigant qu'un effort régulier (200W). La puissance 4 "punit" les variations.

### B. Le TSS (Training Stress Score)

C'est le score final de la séance.

```python
tss = (duration_sec * normalized_power * intensity_factor) / (ftp * 3600) * 100
```

On compare l'effort (NP) à ton FTP. Si NP = FTP pendant 1h, TSS = 100.

---

## 4. Le Stockage : `src/database/client.py`

Tu as deux types de données à stocker, et tu le fais intelligemment.

### A. L'activité (Métadonnées)

Une insertion SQL classique (`INSERT INTO activities...`) pour stocker le résumé (TSS Total, Durée, Date).
Retourne l'`activity_id`.

### B. Les Streams (Big Data)

Une activité de 5h = 18 000 points. Faire 18 000 `INSERT` serait trop lent.
Tu utilises **COPY** de PostgreSQL (le chemin rapide).

```python
# src/database/client.py
with conn.cursor().copy(f"COPY activity_streams (...) FROM STDIN") as copy:
    for record in df_final.itertuples(index=False):
        copy.write_row(record)
```

C'est la méthode professionnelle pour charger des Séries Temporelles.

---

## Résumé

Ton pipeline est **robuste**.

1.  Il ne bloque pas l'utilisateur (Async).
2.  Il normalise les données (1Hz) pour rendre les maths justes.
3.  Il utilise des algorithmes scientifiques (Minetti, Banister).
4.  Il écrit en base de manière optimisée (COPY).

C'est du code de niveau "Production" ! 🚀
