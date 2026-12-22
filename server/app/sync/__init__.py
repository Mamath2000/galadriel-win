"""Réception des scans du téléphone par Syncthing, activable par instance (homelab#471).

L'instance enregistre un **état voulu** et une **demande** dans la base commune (`requests.py`), sans secret ni chemin ;
la console, seule à détenir la clé de l'API de Syncthing, fait converger Syncthing vers cet état (`worker.py`).
"""
