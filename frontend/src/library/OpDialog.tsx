import { useEffect, useMemo, useRef, useState } from "react";
import { photos, type FolderInfo } from "./api";
import { ops, type OpInfo, type OpKind, type OpPreview, type OpRequest } from "./ops";

const TITLES: Record<Exclude<OpKind, "reorder">, string> = {
  create_folder: "Nouveau dossier",
  rename_folder: "Renommer le dossier",
  move_folder: "Déplacer le dossier",
  merge_folders: "Fusionner le dossier",
  delete_folder: "Supprimer le dossier",
  delete_photos: "Supprimer les photos",
  move_photos: "Déplacer les photos",
};

const SUBS: Record<Exclude<OpKind, "reorder">, string> = {
  create_folder: "Le dossier est créé sur disque, dans le dossier courant.",
  rename_folder: "Les photos nommées d'après le dossier (« nom - 001 ») sont renommées avec lui.",
  move_folder: "Le dossier garde son nom et son contenu.",
  merge_folders: "Ses photos, sous-dossiers et fichiers passent dans le dossier choisi, puis il disparaît. Les photos nommées d'après lui sont renumérotées à la suite.",
  delete_folder: "Le dossier, ses sous-dossiers et leurs fichiers vont à la corbeille, d'où ils se restaurent.",
  delete_photos: "Les photos (et leur RAW, leur XMP) vont à la corbeille, d'où elles se restaurent.",
  move_photos: "Les photos nommées d'après leur dossier sont renumérotées à la suite dans le dossier d'arrivée.",
};

/**
 * Fenêtre d'une opération sur les fichiers : saisie, aperçu en direct (rien n'est modifié), puis exécution.
 * L'exécution n'est possible que si l'aperçu ne signale aucune collision.
 */
export function OpDialog(p: {
  kind: Exclude<OpKind, "reorder">;
  folder: { id: number; name: string; rel_path: string }; // dossier courant
  folders: FolderInfo[];
  uids?: string[];
  onDone: (op: OpInfo) => void;
  onClose: () => void;
}) {
  const [name, setName] = useState(p.kind === "rename_folder" ? p.folder.name : "");
  const [dest, setDest] = useState<number | "">("");
  const [preview, setPreview] = useState<OpPreview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const first = useRef<HTMLInputElement & HTMLSelectElement>(null);
  const danger = p.kind === "delete_folder" || p.kind === "delete_photos";
  const needsName = p.kind === "create_folder" || p.kind === "rename_folder";
  const needsDest = p.kind === "move_folder" || p.kind === "merge_folders" || p.kind === "move_photos";

  useEffect(() => first.current?.focus(), []);
  const close = useRef(p.onClose);
  close.current = p.onClose;
  useEffect(() => {
    const esc = (e: KeyboardEvent) => e.key === "Escape" && !busy && close.current();
    addEventListener("keydown", esc);
    return () => removeEventListener("keydown", esc);
  }, [busy]);

  // Destinations possibles : jamais le dossier lui-même ni (pour un dossier) un de ses sous-dossiers.
  const destinations = useMemo(() => {
    const inside = (rel: string) => p.folder.rel_path !== "" && (rel === p.folder.rel_path || rel.startsWith(p.folder.rel_path + "/"));
    return [...p.folders]
      .filter((f) => (p.kind === "move_photos" ? f.id !== p.folder.id : !inside(f.rel_path)))
      .sort((a, b) => a.rel_path.localeCompare(b.rel_path, "fr"));
  }, [p.folders, p.folder, p.kind]);

  const request: OpRequest | null = useMemo(() => {
    switch (p.kind) {
      case "create_folder":
        return name.trim() ? { kind: p.kind, parent: p.folder.id, name } : null;
      case "rename_folder":
        return name.trim() ? { kind: p.kind, folder: p.folder.id, name } : null;
      case "move_folder":
        return dest === "" ? null : { kind: p.kind, folder: p.folder.id, parent: dest };
      case "merge_folders":
        return dest === "" ? null : { kind: p.kind, folder: p.folder.id, into: dest };
      case "move_photos":
        return dest === "" ? null : { kind: p.kind, uids: p.uids, into: dest };
      case "delete_folder":
        return { kind: p.kind, folder: p.folder.id };
      case "delete_photos":
        return { kind: p.kind, uids: p.uids };
    }
  }, [p.kind, p.folder.id, p.uids, name, dest]);

  // Aperçu recalculé à chaque saisie (après une courte pause).
  useEffect(() => {
    setPreview(null);
    setError(null);
    if (!request) return;
    let live = true;
    const t = window.setTimeout(() => {
      ops
        .preview(request)
        .then((r) => live && setPreview(r))
        .catch((e) => live && setError((e as Error).message));
    }, 250);
    return () => {
      live = false;
      window.clearTimeout(t);
    };
  }, [request]);

  const run = async () => {
    if (!request || !preview?.ok) return;
    setBusy(true);
    setError(null);
    try {
      p.onDone(await ops.run(request));
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };

  const title = TITLES[p.kind];
  const label = (f: FolderInfo) => f.rel_path || "Bibliothèque (racine)";
  const shown = preview?.sample.slice(0, 8) ?? [];

  return (
    <div className="dialog-backdrop" onClick={() => !busy && p.onClose()}>
      <form
        className="dialog op-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="op-title"
        onClick={(e) => e.stopPropagation()}
        onSubmit={(e) => {
          e.preventDefault();
          void run();
        }}
      >
        <h2 id="op-title">{title}</h2>
        <p className="dialog-sub">
          {p.kind === "delete_photos" || p.kind === "move_photos" ? `${photos(p.uids?.length ?? 0)} sélectionnée(s). ` : `« ${p.folder.rel_path || "Bibliothèque"} ». `}
          {SUBS[p.kind]}
        </p>
        {needsName && (
          <label className="field">
            Nom
            <input ref={first} value={name} onChange={(e) => setName(e.target.value)} maxLength={200} autoComplete="off" />
          </label>
        )}
        {needsDest && (
          <label className="field">
            {p.kind === "move_folder" ? "Déplacer dans" : p.kind === "merge_folders" ? "Fusionner dans" : "Vers le dossier"}
            <select ref={first} className="select" value={dest} onChange={(e) => setDest(e.target.value ? Number(e.target.value) : "")}>
              <option value="">Choisir un dossier…</option>
              {destinations.map((f) => (
                <option key={f.id} value={f.id}>
                  {label(f)}
                </option>
              ))}
            </select>
          </label>
        )}

        <div className="op-preview" aria-live="polite">
          {!request ? null : !preview && !error ? (
            <span className="muted">Aperçu…</span>
          ) : preview ? (
            <>
              <div className="op-counts">
                {preview.files > 0 && <span>{preview.files} fichier{preview.files > 1 ? "s" : ""} touché{preview.files > 1 ? "s" : ""}</span>}
                {preview.renamed > 0 && <span>{photos(preview.renamed)} renommée(s)</span>}
                {preview.photos > 0 && <span>{photos(preview.photos)} concernée(s)</span>}
                {preview.files === 0 && preview.photos === 0 && <span>Aucune photo touchée</span>}
              </div>
              {preview.errors.map((m) => (
                <p key={m} className="error" role="alert">
                  {m}
                </p>
              ))}
              {preview.warnings.map((m) => (
                <p key={m} className="op-warning">
                  {m}
                </p>
              ))}
              {preview.ok && shown.length > 0 && preview.renamed > 0 && (
                <ul className="op-sample">
                  {shown.map((s) => (
                    <li key={s.from}>
                      <span className="from">{s.from.split("/").pop()}</span>
                      <span aria-hidden="true"> → </span>
                      <span className="to">{s.to.split("/").pop()}</span>
                    </li>
                  ))}
                  {preview.renamed > shown.length && <li className="muted">et {preview.renamed - shown.length} autre(s)…</li>}
                </ul>
              )}
            </>
          ) : null}
          {error && (
            <p className="error" role="alert">
              {error}
            </p>
          )}
        </div>

        <div className="dialog-actions">
          <button type="button" className="btn" onClick={p.onClose} disabled={busy}>
            Annuler
          </button>
          <button type="submit" className={`btn ${danger ? "danger" : "primary"}`} disabled={!preview?.ok || busy}>
            {busy ? "En cours…" : danger ? "Mettre à la corbeille" : title.split(" ")[0]}
          </button>
        </div>
      </form>
    </div>
  );
}
