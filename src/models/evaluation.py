import numpy as np
import pandas as pd
from sklearn.model_selection import TimeSeriesSplit
from sklearn.metrics import mean_absolute_error, mean_squared_error
import matplotlib.pyplot as plt

class TimeSeriesEvaluator:
    """
    Module d'évaluation pour séries temporelles.
    Utilise 'TimeSeriesSplit' pour éviter de prédire le passé avec le futur.
    C'est la méthode de référence en trading et sport science.
    """
    
    def __init__(self, n_splits=5):
        self.tscv = TimeSeriesSplit(n_splits=n_splits)

    def evaluate(self, model, X, y):
        """
        Effectue une validation croisée temporelle.
        """
        maes = []
        rmses = []
        
        # Le TimeSeriesSplit sépare les données en blocs chronologiques
        for train_index, test_index in self.tscv.split(X):
            X_train, X_test = X.iloc[train_index], X.iloc[test_index]
            y_train, y_test = y.iloc[train_index], y.iloc[test_index]
            
            model.fit(X_train, y_train)
            predictions = model.predict(X_test)
            
            maes.append(mean_absolute_error(y_test, predictions))
            rmses.append(np.sqrt(mean_squared_error(y_test, predictions)))
            
        return {
            "mae_mean": np.mean(maes),
            "mae_std": np.std(maes),
            "rmse_mean": np.mean(rmses),
            "folds": len(maes)
        }

    def plot_predictions(self, y_true, y_pred, title="Validation du Modèle"):
        """
        Visualisation simple des prédictions.
        """
        plt.figure(figsize=(10, 5))
        plt.plot(y_true.values, label="Réel (BPM)", marker='o')
        plt.plot(y_pred, label="Prédit (BPM)", linestyle='--', marker='x')
        plt.title(title)
        plt.legend()
        plt.grid(True)
        plt.show() # Note: En mode agent, l'affichage direct peut être limité
