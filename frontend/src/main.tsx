import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import { Activation, activationToken } from "./auth/Activation";
import { AuthGate, useAuth } from "./auth/AuthProvider";
import { watchSession } from "./auth/http";
import { ownFieldErrors } from "./fieldErrors";
import { NamedGallery } from "./gallery/NamedGallery";
import { linkToken } from "./gallery/routes";
import { ShareLinkGallery } from "./gallery/ShareLinkGallery";
import { hostSetup, inHost, type SetupStatus } from "./library/hostWindow";
import { href, useRoute } from "./router";
import { Install } from "./settings/Install";
import "./theme.css";

watchSession();
ownFieldErrors();

/** Un lien secret (`#/partage/<jeton>`) ouvre sa galerie sans connexion, un lien reçu par e-mail (`#/activation/<jeton>`)
 * la page qui choisit un mot de passe ; le reste passe par la porte de l'application. */
function Root() {
  const [token, setToken] = useState(() => linkToken(location.hash));
  const [activation, setActivation] = useState(() => activationToken(location.hash));
  useEffect(() => {
    const on = () => {
      setToken(linkToken(location.hash));
      setActivation(activationToken(location.hash));
    };
    addEventListener("hashchange", on);
    addEventListener("popstate", on);
    return () => {
      removeEventListener("hashchange", on);
      removeEventListener("popstate", on);
    };
  }, []);
  if (activation) return <Activation key={activation} token={activation} />;
  if (token) return <ShareLinkGallery key={token} token={token} />;
  if (inHost()) return <HostRoot />;
  return (
    <AuthGate>
      <Signed />
    </AuthGate>
  );
}

/** Dans GalWin : l'installation tant qu'elle n'est pas finie, puis l'application (la session s'ouvre seule). */
function HostRoot() {
  const [status, setStatus] = useState<SetupStatus | "none" | null>(null);
  useEffect(() => {
    void hostSetup()
      .then((h) => (h ? h.status() : null))
      .catch(() => null)
      .then((s) => setStatus(s ?? "none"));
  }, []);
  if (status === null) return <div className="auth-screen" role="status">Démarrage de GalWin…</div>;
  if (status !== "none" && status.step !== "done") return <Install initial={status} />;
  return (
    <AuthGate>
      <Signed />
    </AuthGate>
  );
}

/** Connecté : la galerie d'un partage a sa propre coquille, sans rien de l'application. Au lancement de GalWin (aucune
 * adresse demandée), l'écran État, avec ce qui attend ; sur le site, Explorer. */
function Signed() {
  const { editor, isOwner } = useAuth();
  // avant la première lecture de l'adresse par useRoute : Explorer ne s'affiche pas un instant
  useState(() => {
    if (editor && isOwner && !location.hash) history.replaceState(null, "", href({ name: "settings", section: "status" }));
  });
  const route = useRoute();
  return route.name === "shared" ? <NamedGallery key={route.id} id={route.id} /> : <App />;
}

createRoot(document.getElementById("root")!).render(<Root />);
