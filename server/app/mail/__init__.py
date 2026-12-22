"""E-mails (homelab#458) : file d'envoi (`queue`), textes (`templates`), réglages SMTP (`config`) et envoi (`sender`).

Galadriel et la console déposent dans la file de la base commune ; **seule la console envoie**. Galadriel, la seule
application exposée, ne connaît donc ni le compte SMTP ni son mot de passe.
"""
