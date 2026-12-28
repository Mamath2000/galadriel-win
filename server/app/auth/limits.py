"""Protection contre la force brute (homelab#292) : compte les échecs, pas les requêtes, dans un magasin borné
en mémoire.

Chaque compteur laisse passer `free` échecs, puis refuse (429) pendant un délai qui double à chaque échec de plus,
jusqu'à `max_delay`. Une clé est oubliée `window` secondes après son dernier échec, une fois son délai écoulé.
En mémoire exprès : un seul processus, et un redémarrage (la sortie d'un blocage) remet tout à zéro.
"""

from __future__ import annotations

import ipaddress
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass


@dataclass
class _Entry:
    count: int
    last: float
    until: float


# Au-delà de ce nombre d'entrées parcourues, la plus ancienne part même bloquée.
_EVICT_SCAN = 1000


class FailureLimiter:
    def __init__(
        self,
        *,
        free: int,
        base_delay: float,
        max_delay: float,
        window: float,
        capacity: int = 10_000,
        now: Callable[[], float] = time.monotonic,
    ):
        self.free, self.base_delay, self.max_delay, self.window = free, base_delay, max_delay, window
        self.capacity = capacity
        self.now = now
        self._entries: dict[str, _Entry] = {}

    def __len__(self) -> int:
        return len(self._entries)

    def _live(self, key: str, now: float) -> _Entry | None:
        e = self._entries.get(key)
        if e is None:
            return None
        if now > max(e.until, e.last + self.window):
            del self._entries[key]
            return None
        return e

    def check(self, key: str) -> float:
        """Secondes à attendre avant la prochaine tentative ; 0 si elle peut passer."""
        now = self.now()
        e = self._live(key, now)
        return e.until - now if e and e.until > now else 0.0

    def fail(self, key: str) -> float:
        """Enregistre un échec ; renvoie le délai qu'il déclenche (0 tant que l'on est dans les échecs gratuits)."""
        now = self.now()
        e = self._live(key, now)
        count = (e.count if e else 0) + 1
        delay = 0.0 if count < self.free else min(self.max_delay, self.base_delay * 2 ** min(count - self.free, 30))
        # réinséré : le dictionnaire garde les échecs les plus récents en dernier
        self._entries.pop(key, None)
        self._entries[key] = _Entry(count, now, now + delay if delay else 0.0)
        if len(self._entries) > self.capacity:
            self._evict(now)
        return delay

    def reset(self, key: str) -> None:
        self._entries.pop(key, None)

    def _evict(self, now: float) -> None:
        """Retire la plus ancienne clé non bloquée : inonder le magasin de clés bidon n'en libère pas une bloquée."""
        oldest = None
        for scanned, (key, e) in enumerate(self._entries.items(), 1):
            oldest = oldest if oldest is not None else key
            if e.until <= now:
                del self._entries[key]
                return
            if scanned >= _EVICT_SCAN:
                break
        if oldest is not None:
            del self._entries[oldest]


def ip_key(ip: str | None) -> str:
    """Clé d'un client : une adresse IPv4 telle quelle, une IPv6 par son /64 (une machine détient souvent un /64)."""
    if not ip:
        return "?"
    try:
        addr = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return ip
    if addr.version == 6 and addr.ipv4_mapped:
        return str(addr.ipv4_mapped)
    if addr.version == 6:
        return str(ipaddress.ip_network(f"{addr}/64", strict=False))
    return str(addr)


def account_key(username: str) -> str:
    """Clé d'un compte : le nom tel que saisi, qu'il existe ou non (sinon le compteur les distinguerait)."""
    return username.strip().lower()


MIN = 60.0


class LoginLimits:
    """Connexion : un compte depuis un client (l'attaque ordinaire), un client sur tous les comptes, un compte depuis
    tous les clients (rotation d'adresses). Le dernier ne fait que ralentir : personne n'est verrouillé dehors."""

    def __init__(self, now: Callable[[], float] = time.monotonic):
        self.pair = FailureLimiter(free=5, base_delay=2, max_delay=15 * MIN, window=15 * MIN, now=now)
        self.ip = FailureLimiter(free=20, base_delay=15 * MIN, max_delay=15 * MIN, window=15 * MIN, now=now)
        self.account = FailureLimiter(free=50, base_delay=2, max_delay=5 * MIN, window=60 * MIN, now=now)

    @staticmethod
    def pair_key(account: str, ip: str) -> str:
        return f"{account}\n{ip}"

    def wait(self, account: str, ip: str) -> float:
        return max(self.pair.check(self.pair_key(account, ip)), self.ip.check(ip), self.account.check(account))

    def failed(self, account: str, ip: str) -> float:
        """Enregistre un échec ; renvoie l'attente qu'il déclenche, 0 si l'essai suivant peut passer."""
        return max(self.pair.fail(self.pair_key(account, ip)), self.ip.fail(ip), self.account.fail(account))

    def succeeded(self, account: str, ip: str) -> None:
        self.pair.reset(self.pair_key(account, ip))


class Attempts:
    """Essais d'un secret redemandé à un compte déjà identifié : code, ou mot de passe à confirmer (homelab#419).

    Chaque essai est compté **avant** la vérification : des requêtes parallèles ne passent pas à plusieurs sous la
    limite. Fenêtre longue : attendre un peu ne redonne pas d'essais gratuits à qui a déjà le mot de passe."""

    def __init__(self, now: Callable[[], float] = time.monotonic):
        self._limiter = FailureLimiter(free=5, base_delay=2, max_delay=60 * MIN, window=24 * 60 * MIN, now=now)
        self._lock = threading.Lock()

    def take(self, key: str) -> tuple[float, float]:
        """(attente avant de réessayer, 0 si l'essai est permis ; attente que cet essai coûtera s'il échoue)."""
        with self._lock:
            wait = self._limiter.check(key)
            return (wait, 0.0) if wait > 0 else (0.0, self._limiter.fail(key))

    def succeeded(self, key: str) -> None:
        with self._lock:
            self._limiter.reset(key)
