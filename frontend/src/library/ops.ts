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

export interface OpInfo {
  id: number;
  kind: OpKind | "edit" | "undo";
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

export interface UndoCheck {
  id: number;
  summary: string;
  ok: boolean;
  problems: string[];
}

/** Exécute puis renouvelle l'adresse des images, même en cas d'échec : des fichiers ont pu être renommés. */
const change = (url: string, init: RequestInit) => call<OpInfo>(url, init).finally(filesChanged);

export const ops = {
  preview: (r: OpRequest) => call<OpPreview>("/api/library/ops/preview", json("POST", r)),
  run: (r: OpRequest) => change("/api/library/ops", json("POST", r)),
  history: (f: { folder?: number; photo?: string } = {}) => {
    const q = new URLSearchParams();
    if (f.folder !== undefined) q.set("folder", String(f.folder));
    if (f.photo) q.set("photo", f.photo);
    return call<OpInfo[]>(`/api/library/ops?${q}`);
  },
  undoCheck: (id: number) => call<UndoCheck>(`/api/library/ops/${id}/undo/preview`, { method: "POST" }),
  undo: (id: number) => change(`/api/library/ops/${id}/undo`, { method: "POST" }),
};

export const DELETES: OpInfo["kind"][] = ["delete_folder", "delete_photos"];
