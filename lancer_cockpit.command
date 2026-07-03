#!/bin/bash
# Double-clique ce fichier dans le Finder pour lancer le cockpit.
# (Ou en Terminal : ./lancer_cockpit.command)
cd "$(dirname "$0")" || exit 1
echo "Lancement du cockpit Anybuddy…"
echo "Le navigateur va s'ouvrir sur http://localhost:8501 (Ctrl+C ici pour arrêter)."
exec ./.venv/bin/streamlit run app.py
