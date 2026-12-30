import { useEffect, useRef, useState } from "react";

/** Routage par le fragment d'URL : pas de configuration serveur, liens partageables, retour arrière du navigateur. */
export type SettingsSection = "users" | "security" | "sync" | "status" | "log" | "server" | "folders" | "about";
const SETTINGS: Record<string, SettingsSection> = {
  utilisateurs: "users",
  securite: "security",
  synchro: "sync",
  etat: "status",
  journal: "log",
  serveur: "server", // GalWin : relier ce PC au serveur
  dossiers: "folders", // GalWin : dossiers de ce PC et mode d'archive
  "a-propos": "about",
};

export type Route =
  | { name: "status" } // État, seul : premier écran de GalWin (le même que Paramètres › État)
  | { name: "years" }
  | { name: "year"; year: number }
  | { name: "timeline"; year?: number; month?: number; filter?: TimelineFilter }
  | { name: "map"; year?: number } // carte du monde (homelab#405)
  | { name: "undated" }
  | { name: "search"; q: string }
  | { name: "folder"; id: number }
  | { name: "tag"; id: number }
  | { name: "folders" }
  | { name: "people"; view?: PeopleView; folder?: number } // personnes et groupes de visages (GalWin) ; folder : dossier d'où l'on vient
  | { name: "albums"; edit?: number | "new" }
  | { name: "album"; id: number }
  | { name: "history"; folder?: number; photo?: string } // historique des opérations, annulation
  | { name: "trash" } // corbeille de la bibliothèque (GalWin)
  | { name: "duplicates" } // doublons possibles de la bibliothèque (GalWin)
  | { name: "shares" } // partages en cours (propriétaire)
  | { name: "share-form"; id?: string; folder?: number } // créer (depuis un dossier) ou modifier un partage
  | { name: "my-shares" }
  | { name: "shared"; id: string } // galerie d'un partage : la suite de l'adresse est lue par la galerie
  | { name: "account" } // mon compte : mot de passe, sessions
  | { name: "publish" } // publier la bibliothèque vers le serveur (GalWin, homelab#508)
  | { name: "settings"; section: SettingsSection } // paramètres de l'instance (propriétaire)
  | { name: "atelier" }
  | { name: "atelier-lot"; id: string; group?: string } // trier et grouper ; group : groupe affiché
  | { name: "atelier-edit"; id: string; group?: string; n?: number } // retoucher un groupe (à choisir s'il manque) ; n : rang de la photo dans le groupe (0, 1…)
  | { name: "atelier-group" } // groupes validés, export
  | { name: "atelier-review"; id: string }; // un groupe en détail, ordre de ses photos

/** Écran Personnes : une personne (identifiant), ou une des listes de visages à traiter ; `review`, par défaut. */
export type PeopleView = number | "review" | "loose" | "lone" | "excluded";
const PEOPLE: Record<string, PeopleView> = { "a-verifier": "review", "a-rattacher": "loose", "sans-nom": "lone", exclus: "excluded" };

/** Filtres de la chronologie, tels qu'écrits dans l'URL (`?filtre=lieu`). */
export type TimelineFilter = "lieu" | "a-preciser" | "favoris";
const FILTERS: TimelineFilter[] = ["lieu", "a-preciser", "favoris"];

/** Identifiant public d'un partage (`Share.id`). */
const isShareId = (v?: string): v is string => !!v && /^[0-9a-f]{16}$/.test(v);

export function parse(hash: string): Route {
  const [path, query = ""] = hash.replace(/^#\/?/, "").split("?");
  const [head, a, b, c] = path.split("/");
  const num = (v?: string) => (v && /^\d+$/.test(v) ? Number(v) : undefined);
  switch (head) {
    case "etat":
      return { name: "status" };
    case "explorer": {
      const year = num(a);
      return year ? { name: "year", year } : { name: "years" };
    }
    case "chronologie": {
      const f = new URLSearchParams(query).get("filtre") as TimelineFilter | null;
      return { name: "timeline", year: num(a), month: num(b), filter: f && FILTERS.includes(f) ? f : undefined };
    }
    case "carte":
      return { name: "map", year: num(new URLSearchParams(query).get("annee") ?? undefined) };
    case "historique": {
      const q = new URLSearchParams(query);
      const photo = q.get("photo");
      return { name: "history", folder: num(q.get("dossier") ?? undefined), photo: photo && /^[0-9a-f]{16}$/.test(photo) ? photo : undefined };
    }
    case "corbeille":
      return { name: "trash" };
    case "doublons":
      return { name: "duplicates" };
    case "compte":
      return { name: "account" };
    case "publier":
      return { name: "publish" };
    case "parametres":
    case "reglages": // ancienne adresse
    case "administration": // ancienne adresse
      if (a === "telephones") return { name: "account" }; // ancienne adresse : le téléphone est propre à chaque compte
      return { name: "settings", section: SETTINGS[a ?? ""] ?? "about" };
    case "a-dater":
      return { name: "undated" };
    case "recherche":
      return { name: "search", q: new URLSearchParams(query).get("q") ?? "" };
    case "dossier": {
      const id = num(a);
      return id ? { name: "folder", id } : { name: "folders" };
    }
    case "tag": {
      const id = num(a);
      return id ? { name: "tag", id } : { name: "years" };
    }
    case "dossiers":
      return { name: "folders" };
    case "personnes":
      return { name: "people", view: num(a) ?? PEOPLE[a ?? ""], folder: num(new URLSearchParams(query).get("dossier") ?? undefined) };
    case "partages": {
      if (a === "nouveau") return { name: "share-form", folder: num(new URLSearchParams(query).get("dossier") ?? undefined) };
      return isShareId(a) ? { name: "share-form", id: a } : { name: "shares" };
    }
    case "mes-partages":
      return { name: "my-shares" };
    case "galerie":
      return isShareId(a) ? { name: "shared", id: a } : { name: "my-shares" };
    case "albums": {
      const e = new URLSearchParams(query).get("modifier");
      return { name: "albums", edit: e === "nouveau" ? "new" : num(e ?? undefined) };
    }
    case "album": {
      const id = num(a);
      return id ? { name: "album", id } : { name: "albums" };
    }
    case "atelier": {
      if ((a === "lot" || a === "retoucher") && b && /^[0-9a-f]{16}$/.test(b)) {
        const group = c && /^[0-9a-z]{6,32}$/.test(c) ? c : undefined;
        if (a === "lot") return { name: "atelier-lot", id: b, group };
        return { name: "atelier-edit", id: b, group, n: group ? num(new URLSearchParams(query).get("n") ?? undefined) : undefined };
      }
      if (a === "groupes" || a === "regrouper" || a === "exporter") return { name: "atelier-group" };
      if (a === "groupe" && b && /^[0-9a-z]{6,32}$/.test(b)) return { name: "atelier-review", id: b };
      return { name: "atelier" };
    }
    default:
      return { name: "years" };
  }
}

export function href(r: Route): string {
  switch (r.name) {
    case "status":
      return "#/etat";
    case "years":
      return "#/explorer";
    case "year":
      return `#/explorer/${r.year}`;
    case "timeline":
      return (
        ["#/chronologie", r.year, r.month].filter((v) => v !== undefined).join("/") +
        (r.filter ? `?filtre=${r.filter}` : "")
      );
    case "map":
      return `#/carte${r.year !== undefined ? `?annee=${r.year}` : ""}`;
    case "undated":
      return "#/a-dater";
    case "search":
      return `#/recherche?${new URLSearchParams({ q: r.q })}`;
    case "folder":
      return `#/dossier/${r.id}`;
    case "tag":
      return `#/tag/${r.id}`;
    case "folders":
      return "#/dossiers";
    case "people":
      return (
        ["#/personnes", typeof r.view === "string" ? Object.keys(PEOPLE).find((k) => PEOPLE[k] === r.view) : r.view]
          .filter((v) => v !== undefined)
          .join("/") + (r.folder !== undefined ? `?dossier=${r.folder}` : "")
      );
    case "albums":
      return r.edit === undefined ? "#/albums" : `#/albums?modifier=${r.edit === "new" ? "nouveau" : r.edit}`;
    case "album":
      return `#/album/${r.id}`;
    case "history": {
      const q = new URLSearchParams();
      if (r.folder !== undefined) q.set("dossier", String(r.folder));
      if (r.photo) q.set("photo", r.photo);
      const s = q.toString();
      return `#/historique${s ? `?${s}` : ""}`;
    }
    case "trash":
      return "#/corbeille";
    case "duplicates":
      return "#/doublons";
    case "shares":
      return "#/partages";
    case "share-form":
      return r.id !== undefined ? `#/partages/${r.id}` : `#/partages/nouveau${r.folder !== undefined ? `?dossier=${r.folder}` : ""}`;
    case "my-shares":
      return "#/mes-partages";
    case "shared":
      return `#/galerie/${r.id}`;
    case "account":
      return "#/compte";
    case "publish":
      return "#/publier";
    case "settings":
      return `#/parametres/${Object.keys(SETTINGS).find((k) => SETTINGS[k] === r.section)}`;
    case "atelier":
      return "#/atelier";
    case "atelier-lot":
      return `#/atelier/lot/${r.id}${r.group ? `/${r.group}` : ""}`;
    case "atelier-edit":
      return `#/atelier/retoucher/${r.id}${r.group ? `/${r.group}${r.n !== undefined ? `?n=${r.n}` : ""}` : ""}`;
    case "atelier-group":
      return "#/atelier/groupes";
    case "atelier-review":
      return `#/atelier/groupe/${r.id}`;
  }
}

/** L'adresse sans `photo=` (visionneuse) ni `n=` (photo de l'atelier) : changer de photo ne change pas d'écran. */
export function screenKey(hash: string): string {
  const [path, q = ""] = hash.split("?");
  const params = new URLSearchParams(q);
  params.delete("photo");
  params.delete("n");
  params.delete("diaporama");
  params.delete("diaporama-order");
  return `${path}?${params}`;
}

export function useRoute(): Route {
  const [route, setRoute] = useState(() => parse(location.hash));
  const last = useRef(screenKey(location.hash));
  useEffect(() => {
    const on = () => {
      const key = screenKey(location.hash);
      if (key === last.current) return;
      last.current = key;
      setRoute(parse(location.hash));
      window.scrollTo(0, 0);
    };
    addEventListener("hashchange", on);
    addEventListener("popstate", on);
    return () => {
      removeEventListener("hashchange", on);
      removeEventListener("popstate", on);
    };
  }, []);
  return route;
}
