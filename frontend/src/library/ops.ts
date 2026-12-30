import { call, filesChanged, json } from "./api";

/** Opérations sur les fichiers de la bibliothèque (homelab#421, #422, #423) : toujours un aperçu, puis l'exécution. */
export type OpKind =
  | "create_folder"
  | "rename_folder"
  | "move_folder"
  | "merge_folders"
  | "delete_folder"
  | "delete_photos"
  | "move_photos"
  | "reorder";

export interface OpRequest {
  kind: OpKind;
  folder?: number;
  parent?: number;
  into?: number;
  name?: string;
  uids?: string[];
}

export interface OpPreview {
  kind: OpKind;
  summary: string;
  ok: boolean;
  errors: string[];
  warnings: string[];
  files: number;
  folders: number;
  photos: number;
  renamed: number;
  deleted: number;
  sample: { from: string; to: string }[];
  target: string | null;
}

/** Photo d'une opération, là où elle est maintenant : bibliothèque (`rel`), corbeille (`trash`), ou introuvable. */
export interface OpThumb {
  uid: string | null;
  rel?: string;
  video?: boolean;
  trash?: number;
}

type ChangeValue = string | { taken_at: string; precision: "year" | "month" | "day" | "time" } | null;

/** Champ modifié : la valeur commune à toutes les photos, ou seulement le nombre de valeurs différentes. */
export interface OpChange {
  field: "date" | "place" | "description" | "gps" | "orientation";
  before: ChangeValue;
  before_count: number;
  after: ChangeValue;
  after_count: number;
}

export interface OpDetail {
  thumbs: OpThumb[]; // au plus 24
  from: string[]; // dossiers de départ, ou ceux où l'opération a eu lieu si `to` est absent
  from_count: number;
  to: string | null;
  changes: OpChange[];
  added: string[]; // tags
  removed: string[];
}

export interface OpInfo {
  id: number;
  kind: OpKind | "edit" | "undo" | "missing"; // missing : photos qu'un scan n'a plus trouvées
  status: "running" | "done" | "failed" | "undone";
  summary: string;
  user: string | null;
  created_at: string;
  finished_at: string | null;
  undo_of: number | null;
  undone_by: number | null;
  error: string | null;
  files: number;
  photos: number;
  undoable: boolean;
  purged: boolean;
  trash_until: string | null;
  target: string | null;
  target_id?: number | null;
}

/** Ligne de l'historique : l'opération et ce qu'elle a changé. */
export interface OpEntry extends OpInfo {
  detail: OpDetail;
}

export interface UndoCheck {
  id: number;
  summary: string;
  ok: boolean;
  problems: string[];
}

/** Photo de la corbeille ; à partir de `taken_at`, la fiche d'une photo disparue. */
export interface TrashPhoto {
  uid: string;
  rel: string;
  taken_at?: string | null;
  precision?: "year" | "month" | "day" | "time" | null;
  description?: string | null;
  place?: string | null;
  tags?: string[];
  favorite?: boolean;
}

export interface TrashEntry {
  id: number; // l'opération : restaurer, c'est l'annuler
  kind: "delete_folder" | "delete_photos" | "missing";
  summary: string;
  user: string | null;
  created_at: string;
  restorable: boolean;
  count: number;
  size: number;
  photos: TrashPhoto[]; // au plus 2 000
}

/** Exécute puis renouvelle l'adresse des images, même en cas d'échec : des fichiers ont pu être renommés. */
const change = (url: string, init: RequestInit) => call<OpInfo>(url, init).finally(filesChanged);

export const ops = {
  preview: (r: OpRequest) => call<OpPreview>("/api/library/ops/preview", json("POST", r)),
  run: (r: OpRequest) => change("/api/library/ops", json("POST", r)),
  history: (f: { folder?: number; photo?: string; limit?: number } = {}) => {
    const q = new URLSearchParams();
    if (f.limit) q.set("limit", String(f.limit));
    if (f.folder !== undefined) q.set("folder", String(f.folder));
    if (f.photo) q.set("photo", f.photo);
    return call<OpEntry[]>(`/api/library/ops?${q}`);
  },
  undoCheck: (id: number) => call<UndoCheck>(`/api/library/ops/${id}/undo/preview`, { method: "POST" }),
  undo: (id: number) => change(`/api/library/ops/${id}/undo`, { method: "POST" }),
  trash: () => call<TrashEntry[]>("/api/library/trash"),
  trashThumb: (op: number, uid: string) => `/api/library/trash/${op}/${uid}/thumb/320`,
  /** Définitif. Seulement les entrées affichées : ce qui est arrivé depuis reste. */
  emptyTrash: (ids: number[]) => call<{ emptied: number; photos: number }>("/api/library/trash/empty", json("POST", { ids })),
};

export const DELETES: OpInfo["kind"][] = ["delete_folder", "delete_photos"];
