"""Textes des e-mails, en français, en deux versions (texte et HTML).

Chaque modèle reçoit un `Context` et rend un `Draft` : un titre, des paragraphes, au plus un bouton. La mise en page et
l'échappement sont faits une seule fois, dans `render` : un modèle n'écrit jamais de HTML.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

INVITE, RESET, SHARE = "invite", "reset", "share"
PASSWORD_CHANGED, NEW_LOGIN = "password_changed", "new_login"
BACKUP_FAILED, TEST = "backup_failed", "test"
INBOX_WAITING = "inbox_waiting"
SYNC_DEVICE = "sync_device"
SYNC_STATION = "sync_station"
TWO_FACTOR_ON, TWO_FACTOR_OFF, TWO_FACTOR_RESET = "two_factor_on", "two_factor_off", "two_factor_reset"
PASSKEY_ADDED, PASSKEY_REMOVED = "passkey_added", "passkey_removed"

INVITE_DAYS = 7  # validité d'un lien d'activation
RESET_HOURS = 1  # validité d'un lien de mot de passe oublié


@dataclass(frozen=True)
class Context:
    name: str  # nom du destinataire, ou son identifiant
    username: str
    url: str  # adresse publique de Galadriel
    instance: str = ""  # nom de l'instance
    role: str = "reader"  # rôle dans l'instance
    link: str = ""  # lien à usage unique (invitation, mot de passe)
    params: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Draft:
    subject: str
    title: str
    paragraphs: list[str]
    button: tuple[str, str] | None = None  # libellé, adresse
    footer: str = ""


def one_line(value: object, limit: int = 120) -> str:
    """Valeur saisie par quelqu'un, sans saut de ligne ni caractère de contrôle (elle peut aller dans un en-tête)."""
    text = " ".join(re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", " ", str(value or "")).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _invite(c: Context) -> Draft:
    what = {
        "owner": f"la photothèque « {c.instance} » vous est ouverte comme propriétaire. Vous pourrez y ranger, dater, "
        "taguer et partager les photos.",
        "operator": f"la photothèque « {c.instance} » vous est ouverte comme opérateur. Vous pourrez y importer, "
        "dater, taguer et ranger les photos.",
    }.get(c.role, f"la photothèque « {c.instance} » vous est ouverte en consultation.")
    return Draft(
        subject="Votre invitation sur Galadriel",
        title="Votre invitation sur Galadriel",
        paragraphs=[what, f"Votre identifiant de connexion : {c.username}"],
        button=("Choisir mon mot de passe", c.link),
        footer=f"Ce lien est valable {INVITE_DAYS} jours et ne sert qu'une fois. Vous n'attendiez pas cet e-mail ? "
        "Ignorez-le : le compte ne s'ouvre pas sans ce lien.",
    )


def _reset(c: Context) -> Draft:
    return Draft(
        subject="Choisir un nouveau mot de passe",
        title="Choisir un nouveau mot de passe",
        paragraphs=[
            "un nouveau mot de passe a été demandé pour votre compte Galadriel.",
            f"Votre identifiant de connexion : {c.username}",
        ],
        button=("Choisir mon mot de passe", c.link),
        footer=f"Ce lien est valable {RESET_HOURS} heure et ne sert qu'une fois. Vous n'avez rien demandé ? Ignorez "
        "cet e-mail : votre mot de passe actuel reste valable.",
    )


def _share(c: Context) -> Draft:
    by, name = one_line(c.params.get("by")) or "Quelqu'un", one_line(c.params.get("name"))
    return Draft(
        subject=f"{by} partage des photos avec vous",
        title=f"{by} partage des photos avec vous",
        paragraphs=[f"le partage « {name} » vous attend dans Galadriel, avec votre compte habituel ({c.username})."],
        button=("Voir les photos", f"{c.url}/#/galerie/{c.params.get('share', '')}"),
    )


def _password_changed(c: Context) -> Draft:
    return Draft(
        subject="Votre mot de passe a été changé",
        title="Votre mot de passe a été changé",
        paragraphs=[
            f"le mot de passe de votre compte Galadriel ({c.username}) vient d'être changé, le {c.params.get('when')}. "
            "Vos autres sessions ont été fermées.",
            "Ce n'était pas vous ? Choisissez tout de suite un nouveau mot de passe avec « Mot de passe oublié », sur "
            "la page de connexion, et prévenez la personne qui gère votre photothèque.",
        ],
        button=("Ouvrir Galadriel", c.url),
    )


def _new_login(c: Context) -> Draft:
    return Draft(
        subject="Nouvelle connexion à votre compte",
        title="Nouvelle connexion à votre compte",
        paragraphs=[
            f"votre compte Galadriel ({c.username}) vient d'être ouvert depuis un navigateur jamais utilisé.",
            f"Le {c.params.get('when')}, {one_line(c.params.get('browser'))}, adresse {one_line(c.params.get('ip'))}.",
            "C'était vous ? Rien à faire. Sinon, changez votre mot de passe : cela ferme toutes les autres sessions.",
        ],
        button=("Ouvrir Galadriel", c.url),
    )


def _backup_failed(c: Context) -> Draft:
    what = f"la sauvegarde de l'instance « {c.instance} » a échoué" if c.instance else "une sauvegarde a échoué"
    return Draft(
        subject="Échec d'une sauvegarde",
        title="Échec d'une sauvegarde",
        paragraphs=[f"{what}, le {c.params.get('when')}.", one_line(c.params.get("detail"), 500)],
        footer="Le détail est dans la console de gestion des instances.",
    )


def _inbox_waiting(c: Context) -> Draft:
    photos, lots = int(c.params.get("photos") or 0), int(c.params.get("lots") or 0)
    what = "une photo attend" if photos == 1 else f"{photos} photos attendent"
    where = "" if lots <= 1 else f", réparties en {lots} lots"
    return Draft(
        subject="Des photos attendent dans la boîte d'arrivée"
        if photos != 1
        else "Une photo attend dans la boîte d'arrivée",
        title="Des photos à ranger",
        paragraphs=[f"{what} dans la boîte d'arrivée de la photothèque « {c.instance} »{where}."],
        footer="Un seul e-mail par jour, et seulement quand de nouvelles photos sont arrivées. Pour ne plus le "
        "recevoir : Mon compte, dans Galadriel.",
    )


def _sync_device(c: Context) -> Draft:
    name, short, by = (
        one_line(c.params.get("name")) or "Téléphone",
        one_line(c.params.get("short"), 10),
        one_line(c.params.get("by")),
    )
    who = f", déclaré par {by}" if by else ""
    return Draft(
        subject="Un téléphone envoie maintenant ses photos",
        title="Nouveau téléphone pour la boîte d'arrivée",
        paragraphs=[
            f"le téléphone « {name} » (identifiant {short}…){who}, peut maintenant envoyer ses photos dans la boîte "
            f"d'arrivée de la photothèque « {c.instance} ».",
            "C'est normal si vous ou un opérateur de la photothèque venez de l'ajouter. Sinon, retirez-le dans "
            "Galadriel, écran Téléphone, et changez votre mot de passe.",
        ],
        button=("Ouvrir Galadriel", c.url),
    )


def _sync_station(c: Context) -> Draft:
    name, short, by = (
        one_line(c.params.get("name")) or "PC",
        one_line(c.params.get("short"), 10),
        one_line(c.params.get("by")),
    )
    who = f", déclaré par {by}" if by else ""
    return Draft(
        subject="Un PC GalWin reçoit maintenant l'atelier",
        title="Nouveau PC GalWin",
        paragraphs=[
            f"le PC « {name} » (identifiant {short}…){who}, reçoit maintenant l'atelier de la photothèque "
            f"« {c.instance} » et peut y écrire.",
            "C'est normal si vous venez d'installer ou de réinstaller GalWin. Sinon, retirez ce poste dans Galadriel "
            "et changez votre mot de passe.",
        ],
        button=("Ouvrir Galadriel", c.url),
    )


def _two_factor_on(c: Context) -> Draft:
    return Draft(
        subject="Double authentification activée",
        title="Double authentification activée",
        paragraphs=[
            f"la double authentification de votre compte Galadriel ({c.username}) vient d'être activée, le "
            f"{c.params.get('when')}. Un code de votre application sera demandé après votre mot de passe, et vos "
            "autres sessions ont été fermées.",
            "Si vous perdez votre téléphone, un propriétaire de votre photothèque peut la réinitialiser.",
            "Ce n'était pas vous ? Prévenez tout de suite la personne qui gère votre photothèque.",
        ],
        button=("Ouvrir Galadriel", c.url),
    )


def _two_factor_off(c: Context) -> Draft:
    return Draft(
        subject="Double authentification désactivée",
        title="Double authentification désactivée",
        paragraphs=[
            f"la double authentification de votre compte Galadriel ({c.username}) vient d'être désactivée, le "
            f"{c.params.get('when')}. Votre mot de passe suffit de nouveau pour vous connecter.",
            "Ce n'était pas vous ? Changez tout de suite votre mot de passe, puis activez-la de nouveau.",
        ],
        button=("Ouvrir Galadriel", c.url),
    )


def _two_factor_reset(c: Context) -> Draft:
    return Draft(
        subject="Double authentification réinitialisée",
        title="Double authentification réinitialisée",
        paragraphs=[
            f"la double authentification de votre compte Galadriel ({c.username}) vient d'être réinitialisée, le "
            f"{c.params.get('when')}, par la personne qui gère votre photothèque ou le serveur. Vos sessions ont été "
            "fermées et votre mot de passe suffit de nouveau.",
            "Vous ne l'aviez pas demandé ? Prévenez cette personne et changez votre mot de passe.",
        ],
        button=("Ouvrir Galadriel", c.url),
        footer="Pensez à activer de nouveau la double authentification dans Mon compte.",
    )


def _passkey(c: Context, what: str, otherwise: str) -> Draft:
    return Draft(
        subject=f"Clé d'accès {what}",
        title=f"Clé d'accès {what}",
        paragraphs=[
            f"la clé d'accès « {one_line(c.params.get('name'), 60)} » de votre compte Galadriel ({c.username}) vient "
            f"d'être {what}, le {c.params.get('when')}.",
            f"Ce n'était pas vous ? {otherwise}",
        ],
        button=("Ouvrir Galadriel", c.url),
    )


def _passkey_added(c: Context) -> Draft:
    return _passkey(c, "ajoutée", "Retirez-la tout de suite dans Mon compte, puis changez votre mot de passe.")


def _passkey_removed(c: Context) -> Draft:
    return _passkey(c, "retirée", "Changez votre mot de passe : cela ferme toutes les autres sessions.")


def _test(c: Context) -> Draft:
    return Draft(
        subject="E-mail de test",
        title="L'envoi des e-mails fonctionne",
        paragraphs=[
            "cet e-mail a été demandé depuis la console de gestion des instances.",
            f"Les liens des e-mails ouvriront Galadriel à l'adresse {c.url} : vérifiez qu'elle répond depuis le "
            "téléphone d'un proche.",
        ],
        button=("Ouvrir Galadriel", c.url),
    )


# type d'e-mail -> modèle. Le libellé montré dans la console est dans `frontend/src/console/Mails.tsx`.
KINDS: dict[str, Callable[[Context], Draft]] = {
    INVITE: _invite,
    RESET: _reset,
    SHARE: _share,
    PASSWORD_CHANGED: _password_changed,
    NEW_LOGIN: _new_login,
    BACKUP_FAILED: _backup_failed,
    INBOX_WAITING: _inbox_waiting,
    SYNC_DEVICE: _sync_device,
    SYNC_STATION: _sync_station,
    TWO_FACTOR_ON: _two_factor_on,
    TWO_FACTOR_OFF: _two_factor_off,
    TWO_FACTOR_RESET: _two_factor_reset,
    PASSKEY_ADDED: _passkey_added,
    PASSKEY_REMOVED: _passkey_removed,
    TEST: _test,
}

# Styles en ligne : les messageries ignorent les feuilles de style.
_HTML = """<!doctype html>
<html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{title}</title></head>
<body style="margin:0;padding:24px 12px;background:#e9e5dc;font-family:system-ui,-apple-system,'Segoe UI',sans-serif">
<div style="max-width:520px;margin:0 auto;padding:28px;border-radius:12px;background:#f4f1ea;color:#23201a">
<div style="font-size:13px;font-weight:600;color:#6b6458">Galadriel</div>
<h1 style="margin:14px 0 0;font-size:20px;line-height:1.3">{title}</h1>
{body}
</div></body></html>
"""
_P = '<p style="margin:14px 0 0;font-size:15px;line-height:1.6">{}</p>'
_BUTTON = (
    '<p style="margin:20px 0 0"><a href="{}" style="display:inline-block;padding:12px 18px;border-radius:10px;'
    'background:#23201a;color:#f4f1ea;font-size:15px;font-weight:600;text-decoration:none">{}</a></p>'
)
_FOOTER = '<p style="margin:20px 0 0;font-size:12px;line-height:1.5;color:#6b6458">{}</p>'


def render(kind: str, context: Context) -> tuple[str, str, str]:
    """Objet, version texte, version HTML."""
    draft = KINDS[kind](context)
    hello = f"Bonjour {one_line(context.name)},"
    paragraphs = [p for p in draft.paragraphs if p]
    text, body = [hello, *paragraphs], [_P.format(html.escape(p)) for p in [hello, *paragraphs]]
    if draft.button:
        label, url = draft.button
        text.append(f"{label} :\n{url}")
        body.append(_BUTTON.format(html.escape(url, quote=True), html.escape(label)))
    if draft.footer:
        text.append(draft.footer)
        body.append(_FOOTER.format(html.escape(draft.footer)))
    page = _HTML.format(title=html.escape(draft.title), body="\n".join(body))
    return one_line(draft.subject, 150), "\n\n".join(text) + "\n", page


_BROWSERS = (("Edg", "Edge"), ("OPR/", "Opera"), ("Firefox", "Firefox"), ("FxiOS", "Firefox"), ("CriOS", "Chrome"),
             ("SamsungBrowser", "Samsung Internet"), ("Chrome", "Chrome"), ("Safari", "Safari"))  # fmt: skip
_SYSTEMS = (("Android", "Android"), ("iPhone", "iPhone"), ("iPad", "iPad"), ("Windows", "Windows"),
            ("Mac OS", "macOS"), ("Linux", "Linux"))  # fmt: skip


def when_text(at: datetime | None = None) -> str:
    """Date et heure locales du serveur (`TZ`) : « 15/12/2026 à 23:41 »."""
    return (at or datetime.now()).strftime("%d/%m/%Y à %H:%M")


def browser_name(user_agent: str | None) -> str:
    """« Firefox sur Windows », d'après l'en-tête du navigateur (déclaratif : une indication, pas une preuve)."""
    ua = user_agent or ""
    browser = next((label for key, label in _BROWSERS if key in ua), None)
    system = next((label for key, label in _SYSTEMS if key in ua), None)
    if browser is None:
        return "navigateur inconnu"
    return f"{browser} sur {system}" if system else browser
