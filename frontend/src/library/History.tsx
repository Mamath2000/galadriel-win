import { useCallback, useEffect, useState } from "react";
import { Icon, type IconName } from "../icons";
import { href } from "../router";
import { fmt, formatDate, type PhotoItem } from "./api";
import { item } from "./FoundPhotos";
import { DELETES, ops, type OpChange, type OpDetail, type OpEntry, type OpInfo, type OpThumb, type UndoCheck } from "./ops";
import { Tile } from "./Tile";
import { useViewer } from "./viewer";
import "./ops.css";

type Family = "edit" | "move" | "delete" | "other";
const KIND: Record<OpInfo["kind"], [label: string, icon: IconName, family: Family]> = {
  create_folder: ["Dossier créé", "folders", "move"],
  rename_folder: ["Dossier renommé", "folders", "move"],
  move_folder: ["Dossier déplacé", "move", "move"],
  merge_folders: ["Dossiers fusionnés", "received", "move"],
  delete_folder: ["Dossier supprimé", "trash", "delete"],
  delete_photos: ["Photos supprimées", "trash", "delete"],
  move_photos: ["Photos déplacées", "move", "move"],
  reorder: ["Ordre modifié", "flip", "move"],
  edit: ["Informations modifiées", "edit", "edit"],
  undo: ["Annulation", "history", "other"],
  missing: ["Photos disparues", "alert", "delete"],
};
const FILTERS: [Family | "", string][] = [["", "Tout"], ["edit", "Informations"], ["move", "Dossiers et déplacements"], ["delete", "Suppressions"]];
const FIELD: Record<OpChange["field"], [label: string, many: string]> = {
  date: ["Date", "dates différentes"],
  place: ["Lieu", "lieux différents"],
  description: ["Description", "descriptions différentes"],
  gps: ["Position", "positions différentes"],
  orientation: ["Orientation", "orientations différentes"],
};
const TURN: Record<string, string> = {
  "1": "d'origine", "2": "miroir", "3": "demi-tour", "4": "miroir et demi-tour",
  "5": "miroir et quart de tour à gauche", "6": "quart de tour à droite", "7": "miroir et quart de tour à droite", "8": "quart de tour à gauche",
};
const FIRST = 100;
const MOST = 500; // au plus, côté serveur

const time = (iso: string) => new Date(iso).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
const date = (iso: string) => new Date(iso).toLocaleDateString("fr-FR", { dateStyle: "long" });
const plural = (n: number, one: string) => `${fmt(n)} ${one}${n > 1 ? "s" : ""}`;

function dayLabel(iso: string): string {
  const d = new Date(iso);
  const yesterday = new Date();
  yesterday.setDate(yesterday.getDate() - 1);
  if (d.toDateString() === new Date().toDateString()) return "Aujourd'hui";
  if (d.toDateString() === yesterday.toDateString()) return "Hier";
  return d.toLocaleDateString("fr-FR", { weekday: "long", day: "numeric", month: "long", year: "numeric" });
}

function byDay(list: OpEntry[]): [string, OpEntry[]][] {
  const days = new Map<string, OpEntry[]>();
  for (const op of list) {
    const label = dayLabel(op.created_at);
    days.set(label, [...(days.get(label) ?? []), op]);
  }
  return [...days];
}

function value(c: OpChange, side: "before" | "after"): string | null {
  const n = c[`${side}_count`];
  if (n > 1) return `${fmt(n)} ${FIELD[c.field][1]}`;
  const v = c[side];
  if (v === null) return null;
  if (typeof v !== "string") return formatDate(v as unknown as PhotoItem);
  return c.field === "orientation" ? (TURN[v] ?? v) : v;
}

/** Rangée de miniatures : ce qui dépasse la largeur de la carte est coupé, le nombre total reste affiché. */
function Strip({ thumbs, count }: { thumbs: OpThumb[]; count: number }) {
  const viewer = useViewer();
  const live = thumbs.flatMap((t) => (t.rel ? [{ uid: t.uid!, rel: t.rel }] : []));
  if (!thumbs.some((t) => t.uid)) return null;
  return (
    <div className="hc-strip">
      <div className="hc-thumbs">
        {thumbs.map((t, i) =>
          t.trash !== undefined ? (
            <Tile key={i} src={ops.trashThumb(t.trash, t.uid!)} />
          ) : t.rel ? (
            <Tile key={i} uid={t.uid!} video={t.video} label={`Ouvrir la photo ${t.rel}`} onOpen={() => viewer.open(t.uid!, { items: live.map(item) })} />
          ) : (
            <Tile key={i}>
              <span className="found-none">sans miniature</span>
            </Tile>
          ),
        )}
      </div>
      {count > 1 && <span className="hc-count">{plural(count, "photo")}</span>}
    </div>
  );
}

/** Un dossier : son nom, et en petit celui qui le contient. */
function FolderName({ rel }: { rel: string }) {
  const parts = rel.split("/");
  const name = parts.pop() || "Bibliothèque";
  return (
    <span className="hc-folder" title={rel || name}>
      <Icon name="folders" size={16} />
      <span>
        {parts.length > 0 && <small>{parts.join(" / ")} / </small>}
        {name}
      </span>
    </span>
  );
}

/** Avant → après, pour chaque champ, tag ou dossier que l'opération a changé. */
function Details({ op, d }: { op: OpInfo; d: OpDetail }) {
  const gone = KIND[op.kind][2] === "delete";
  const from =
    d.from.length > 2 ? <span title={d.from.join("\n")}>{fmt(d.from_count)} dossiers</span> : d.from.map((rel) => <FolderName key={rel} rel={rel} />);
  const explained = d.changes.length > 0 || d.added.length > 0 || d.removed.length > 0;
  return (
    <>
      {(d.from.length > 0 || d.to !== null) && op.kind !== "undo" && (
        <div className="hc-where">
          {from}
          {(d.to !== null || gone) && d.from.length > 0 && <span className="hc-arrow" aria-label="vers">→</span>}
          {d.to !== null && <span className="hc-new"><FolderName rel={d.to} /></span>}
          {gone && <span className="hc-new">{op.kind === "missing" ? "introuvables sur le PC" : "Corbeille"}</span>}
        </div>
      )}
      {explained && (
        <dl className="hc-changes">
          {d.changes.map((c) => (
            <div key={c.field}>
              <dt>{FIELD[c.field][0]}</dt>
              <dd>
                <span className="hc-old">{value(c, "before") ?? "vide"}</span>
                <span className="hc-arrow" aria-label="devient">→</span>
                <span className="hc-new">{value(c, "after") ?? "vide"}</span>
              </dd>
            </div>
          ))}
          {(d.added.length > 0 || d.removed.length > 0) && (
            <div>
              <dt>Tags</dt>
              <dd>
                {d.added.map((t) => <span key={`+${t}`} className="hc-tag add">+ {t}</span>)}
                {d.removed.map((t) => <span key={`-${t}`} className="hc-tag del">− {t}</span>)}
              </dd>
            </div>
          )}
        </dl>
      )}
      {!explained && (op.kind === "edit" || op.kind === "undo") && <div className="hist-summary">{op.summary}</div>}
      {op.kind === "reorder" && <div className="muted small">Photos renumérotées, dans leur nouvel ordre.</div>}
    </>
  );
}

/** Historique des opérations sur les fichiers, avec annulation et restauration depuis la corbeille (homelab#423). */
export function History(p: { folder?: number; photo?: string; version: number; onChanged: () => void }) {
  const [list, setList] = useState<OpEntry[] | null>(null);
  const [limit, setLimit] = useState(FIRST);
  const [family, setFamily] = useState<Family | "">("");
  const [error, setError] = useState<string | null>(null);
  const [checking, setChecking] = useState<{ id: number; check: UndoCheck } | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(() => {
    ops
      .history({ folder: p.folder, photo: p.photo, limit })
      .then(setList)
      .catch((e) => setError((e as Error).message));
  }, [p.folder, p.photo, limit]);
  useEffect(load, [load, p.version]);

  const ask = async (op: OpInfo) => {
    setNotice(null);
    setError(null);
    try {
      setChecking({ id: op.id, check: await ops.undoCheck(op.id) });
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const undo = async (id: number) => {
    setBusy(true);
    try {
      const r = await ops.undo(id);
      setNotice(`${r.summary} : fait.`);
      setChecking(null);
      load();
      p.onChanged();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const scope = p.folder !== undefined ? "de ce dossier" : p.photo ? "de cette photo" : "";
  const byId = new Map(list?.map((op) => [op.id, op]));
  // Une annulation réussie se lit sur l'opération annulée : pas de carte à elle, sauf si l'autre n'est pas dans la liste.
  const shown = list?.filter(
    (op) => !(op.kind === "undo" && op.status === "done" && byId.has(op.undo_of!)) && (!family || KIND[op.kind][2] === family),
  );

  const card = (op: OpEntry) => {
    const [label, icon, kind] = KIND[op.kind];
    const isDelete = DELETES.includes(op.kind);
    const c = checking?.id === op.id ? checking.check : null;
    const undone = op.undone_by !== null ? byId.get(op.undone_by) : undefined;
    return (
      <li key={op.id} className={`hc hc-${kind} st-${op.status}`}>
        <Strip thumbs={op.detail.thumbs} count={op.photos} />
        <div className="hc-main">
          <div className="hc-top">
            <span className="hc-icon"><Icon name={icon} size={18} /></span>
            <h3>{op.photos === 1 && label.startsWith("Photos") ? label.replace(/s( |$)/g, "$1") : label}</h3>
            <span className="muted small">{[time(op.created_at), op.user].filter(Boolean).join(" · ")}</span>
          </div>
          <Details op={op} d={op.detail} />
          {op.status === "running" && <span className="hc-state">En cours</span>}
          {op.status === "failed" && <span className="hc-state failed">Échouée, rien n'a changé</span>}
          {op.status === "undone" && (
            <span className="hc-state">
              Annulée{undone && ` le ${date(undone.created_at)} à ${time(undone.created_at)}${undone.user ? ` par ${undone.user}` : ""}`}
            </span>
          )}
          {isDelete && op.trash_until && <span className="muted small">Dans la corbeille jusqu'au {date(op.trash_until)}</span>}
          {op.purged && <span className="muted small">Corbeille vidée : ne se restaure plus.</span>}
          {op.error && <div className="error small">{op.error}</div>}
          {c && !c.ok && (
            <div className="hist-problems" role="alert">
              Annulation impossible :
              <ul>
                {c.problems.map((m) => (
                  <li key={m}>{m}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
        {op.undoable && !(c && !c.ok) && (
          <div className="hc-actions">
            {c ? (
              <>
                <span className="small">{isDelete ? "Remettre les fichiers en place ?" : "Revenir à l'état d'avant ?"}</span>
                <button className="btn small primary" onClick={() => undo(op.id)} disabled={busy}>
                  {busy ? "…" : "Confirmer"}
                </button>
                <button className="btn small" onClick={() => setChecking(null)} disabled={busy}>
                  Non
                </button>
              </>
            ) : (
              <button className="btn small" onClick={() => ask(op)} disabled={busy}>
                {isDelete ? "Restaurer…" : "Annuler…"}
              </button>
            )}
          </div>
        )}
      </li>
    );
  };

  return (
    <>
      <div className="page-head">
        <div>
          <div className="crumb">Bibliothèque</div>
          <h1>Historique {scope}</h1>
          <div className="sub">
            Une opération s'annule tant que ses fichiers n'ont pas changé depuis ; une suppression se restaure tant que vous n'avez pas
            vidé la <a href={href({ name: "trash" })}>corbeille</a>.
          </div>
        </div>
        <div className="hc-tools">
          <div className="seg" role="radiogroup" aria-label="Type d'opération">
            {FILTERS.map(([k, label]) => (
              <label key={k} className={family === k ? "on" : undefined}>
                <input type="radio" name="family" checked={family === k} onChange={() => setFamily(k)} />
                {label}
              </label>
            ))}
          </div>
          {scope && (
            <a className="btn" href={href({ name: "history" })}>
              Tout l'historique
            </a>
          )}
        </div>
      </div>
      {notice && (
        <div className="toast" role="status">
          {notice}
          <button aria-label="Fermer" onClick={() => setNotice(null)}>
            ×
          </button>
        </div>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {shown?.length === 0 && <div className="notice">{family ? "Aucune opération de ce type." : "Aucune opération pour l'instant."}</div>}
      {byDay(shown ?? []).map(([label, day]) => (
        <section key={label} className="hc-day">
          <h2>{label}</h2>
          <ol className="hc-list">{day.map(card)}</ol>
        </section>
      ))}
      {list && list.length >= limit && (
        <p className="muted small hc-more">
          Les {fmt(list.length)} dernières opérations seulement.
          {limit < MOST && (
            <button className="btn small" onClick={() => setLimit(MOST)}>
              Voir plus loin
            </button>
          )}
        </p>
      )}
    </>
  );
}
