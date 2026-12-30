import { call, filesChanged, formatDate, json, type PhotoItem, type TagRef } from "./api";

/** Écran « Modifier le dossier » (homelab#533) : ce qu'on prépare, sans rien écrire, et l'envoi en une fois. */

export interface EditPhoto extends PhotoItem {
  name: string;
  size: number;
  lat: number | null;
  lon: number | null;
  tags: TagRef[];
  /** `off` : coupée, tout compte fait ; `own` : réglage propre à la photo ; `names` : personnes confirmées. */
  detection: { off: boolean; own: boolean | null; status: "new" | "done"; faces: number; names: string[] };
}

export interface EditFolder {
  id: number;
  name: string;
  path: string; // relatif au dossier ouvert
  count: number;
  off: boolean;
  own: boolean | null;
}

export interface EditView extends EditFolder {
  rel_path: string;
  folders: EditFolder[]; // tous les sous-dossiers ; vide pour un sous-dossier qu'on affiche depuis son parent
  photos: EditPhoto[];
}

/** Numéro d'un dossier, ou clé d'un dossier à créer (`new-1`). */
export type Key = number | string;

/** Changements préparés pour une photo : champ absent = inchangé, `null` = effacé. */
export interface Draft {
  date?: string | null;
  place?: string | null;
  gps?: [number, number] | null;
  near?: boolean; // `gps` vient du lieu choisi : un autre lieu la remplace (pas envoyé)
  add?: TagRef[];
  remove?: TagRef[];
  off?: boolean;
}

export interface Plan {
  drafts: Record<string, Draft>;
  moves: Record<string, Key>; // photo -> dossier d'arrivée
  orders: Record<Key, string[]>; // ordre choisi, entier
  created: { key: string; name: string }[];
  folderOff: Record<Key, boolean>;
  forget: Set<string>; // photos coupées dont on retire les noms
  gone: Set<string>; // photos à mettre à la corbeille : rien d'autre n'est préparé pour elles
}

export const emptyPlan = (): Plan => ({ drafts: {}, moves: {}, orders: {}, created: [], folderOff: {}, forget: new Set(), gone: new Set() });

export interface SaveResult {
  steps: string[];
  photos: number;
  deleted: number; // mises à la corbeille
  failed: { uid: string; error: string }[];
}

const base = "/api/library/folder-edit";

export const folderEdit = {
  view: (id: number) => call<EditView>(`${base}/${id}`),
  names: (target: { uids: string[] } | { folder: number }) =>
    call<{ names: { name: string; photos: number }[]; uids: string[] }>(`${base}/names/preview`, json("POST", target)),
  check: (body: unknown) => call<{ problems: string[] }>(`${base}/preview`, json("POST", body)),
  save: (body: unknown) => call<SaveResult>(base, json("POST", body)).finally(filesChanged),
  undo: (steps: string[]) => call<{ undone: number }>(`${base}/undo`, json("POST", { steps })).finally(filesChanged),
};

const sameTag = (a: TagRef, b: TagRef) => a.category === b.category && a.name.toLowerCase() === b.name.toLowerCase();
export const hasTag = (list: TagRef[], t: TagRef) => list.some((x) => sameTag(x, t));

/** Date d'une photo telle que l'API l'attend : AAAA, AAAA-MM, AAAA-MM-JJ ou AAAA-MM-JJ HH:MM:SS. */
export function dateOf(p: PhotoItem): string | null {
  if (!p.taken_at || !p.precision) return null;
  const length = { year: 4, month: 7, day: 10, time: 19 }[p.precision];
  return p.taken_at.slice(0, length).replace("T", " ");
}

/** Jour (ou mois, ou année) et heure d'une date : ils se modifient séparément. */
export const dayOf = (text: string | null) => text?.slice(0, 10) ?? null;
export const timeOf = (text: string | null) => (text && text.length > 10 ? text.slice(11, 16) : null);
/** Change le jour et garde l'heure ; sans jour précis, il n'y a plus d'heure. */
export const withDay = (text: string | null, day: string) => day + (day.length === 10 && text && text.length > 10 ? text.slice(10) : "");

/** Date de l'API, en toutes lettres. */
export function showDate(text: string | null): string {
  if (!text) return "Sans date";
  const precision = text.length > 10 ? "time" : text.length > 7 ? "day" : text.length > 4 ? "month" : "year";
  const taken_at = text.length > 10 ? text.replace(" ", "T") : `${text}${"-01-01".slice(text.length - 4)}T00:00`;
  return formatDate({ taken_at, precision } as PhotoItem);
}

export interface DateFields {
  year: string;
  month: string;
  day: string;
}

export function fieldsOf(day: string | null): DateFields {
  const [y = "", m = "", d = ""] = (day ?? "").split("-");
  return { year: y, month: m && String(Number(m)), day: d && String(Number(d)) };
}

/** Date saisie ; `null` si tout est vide, `undefined` si elle est incomplète ou impossible. */
export function readDate({ year, month, day }: DateFields): string | null | undefined {
  if (!year && !month && !day) return null;
  if (!/^\d{4}$/.test(year) || (day && !month)) return undefined;
  const [m, d] = [Number(month || 1), Number(day || 1)];
  const real = new Date(Date.UTC(2000, m - 1, d));
  real.setUTCFullYear(Number(year), m - 1, d);
  if (real.getUTCMonth() !== m - 1 || real.getUTCDate() !== d) return undefined;
  const two = (v: string) => v.padStart(2, "0");
  return year + (month && `-${two(month)}`) + (day && `-${two(day)}`);
}

/** Heure saisie (« 15:30 », « 9h05 ») ; `null` si vide, `undefined` si illisible. */
export function readTime(text: string): string | null | undefined {
  if (!text.trim()) return null;
  const m = /^\s*([01]?\d|2[0-3])\s*[:hH]\s*([0-5]\d)\s*$/.exec(text);
  return m ? `${m[1].padStart(2, "0")}:${m[2]}` : undefined;
}

/** « 45.6286, -1.0281 » ; `null` si vide, `undefined` si illisible. */
export function readGps(text: string): [number, number] | null | undefined {
  if (!text.trim()) return null;
  const m = /^\s*(-?\d+(?:\.\d+)?)\s*[,;\s]\s*(-?\d+(?:\.\d+)?)\s*$/.exec(text);
  if (!m) return undefined;
  const [lat, lon] = [Number(m[1]), Number(m[2])];
  return Math.abs(lat) <= 90 && Math.abs(lon) <= 180 ? [lat, lon] : undefined;
}

const gpsOf = (p: EditPhoto): [number, number] | null => (p.lat === null || p.lon === null ? null : [p.lat, p.lon]);
export const showGps = (g: [number, number] | null) => (g ? `${+g[0].toFixed(6)}, ${+g[1].toFixed(6)}` : "");

/** Photo telle qu'elle sera après l'enregistrement. */
export interface Shown {
  photo: EditPhoto;
  folder: Key;
  date: string | null;
  place: string | null;
  gps: [number, number] | null;
  tags: TagRef[];
  off: boolean;
  names: string[]; // personnes identifiées qui restent
  todo: boolean; // à analyser
  changed: boolean; // par elle-même : le réglage de son dossier ne compte pas
}

/** Dossiers et photos déjà lus, et ce qu'on prépare : tout ce que l'écran affiche en découle. */
export class Desk {
  constructor(
    readonly root: EditView,
    readonly views: Record<Key, EditView>, // dossiers déjà ouverts, le premier compris
    readonly plan: Plan,
  ) {}

  /** Les photos déjà lues, par identifiant. */
  readonly all: Map<string, EditPhoto> = new Map();

  static of(root: EditView, views: Record<Key, EditView>, plan: Plan): Desk {
    const d = new Desk(root, views, plan);
    for (const v of Object.values(views)) for (const p of v.photos) d.all.set(p.uid, p);
    return d;
  }

  get folders(): { key: Key; name: string; path: string; fresh: boolean }[] {
    return [
      { key: this.root.id, name: this.root.name, path: "", fresh: false },
      ...this.root.folders.map((f) => ({ key: f.id, name: f.path, path: f.path, fresh: false })),
      ...this.plan.created.map((c) => ({ key: c.key, name: c.name, path: c.name, fresh: true })),
    ];
  }

  name(key: Key): string {
    return this.folders.find((f) => f.key === key)?.name ?? "";
  }

  /** Détection coupée dans ce dossier : réglage préparé, sinon le sien, sinon celui de son parent. */
  folderIsOff(key: Key): boolean {
    if (key in this.plan.folderOff) return this.plan.folderOff[key];
    if (key === this.root.id) return this.root.off;
    const f = this.root.folders.find((x) => x.id === key);
    if (f && f.own !== null) return f.own;
    const up = f?.path.includes("/") ? f.path.slice(0, f.path.lastIndexOf("/")) : "";
    const parent = up ? this.root.folders.find((x) => x.path === up) : undefined;
    return this.folderIsOff(parent?.id ?? this.root.id);
  }

  at(uid: string): Key {
    return this.plan.moves[uid] ?? this.all.get(uid)!.folder_id;
  }

  count(key: Key): number {
    const f = key === this.root.id ? this.root : this.root.folders.find((x) => x.id === key);
    let n = f?.count ?? 0;
    for (const [uid, to] of Object.entries(this.plan.moves)) {
      if (to === key) n++;
      if (this.all.get(uid)!.folder_id === key) n--;
    }
    for (const uid of this.plan.gone) if (this.all.get(uid)!.folder_id === key) n--;
    return n;
  }

  /** Photos d'un dossier dans l'ordre où elles seront ; les arrivées à la fin, sauf ordre choisi. */
  list(key: Key): string[] {
    if (this.plan.orders[key]) return this.plan.orders[key];
    return this.usual(key);
  }

  private usual(key: Key): string[] {
    const here = (this.views[key]?.photos ?? []).map((p) => p.uid).filter((u) => !(u in this.plan.moves) && !this.plan.gone.has(u));
    const arrivals = Object.keys(this.plan.moves).filter((u) => this.plan.moves[u] === key);
    return [...here, ...arrivals];
  }

  /** Dossiers dont l'ordre a vraiment changé. */
  get reordered(): Key[] {
    return this.folders.map((f) => f.key).filter((k) => {
      const o = this.plan.orders[k];
      return !!o && o.length > 0 && o.join() !== this.usual(k).join();
    });
  }

  show(uid: string): Shown {
    const photo = this.all.get(uid)!;
    const d = this.plan.drafts[uid] ?? {};
    const folder = this.at(uid);
    const reset = photo.folder_id in this.plan.folderOff; // un dossier réglé reprend ses photos en main
    const own = d.off ?? (reset ? null : photo.detection.own);
    const off = own ?? this.folderIsOff(folder);
    const names = this.plan.forget.has(uid) && off ? [] : photo.detection.names;
    return {
      photo,
      folder,
      off,
      names,
      date: d.date !== undefined ? d.date : dateOf(photo),
      place: d.place !== undefined ? d.place : (photo.place ?? null),
      gps: d.gps !== undefined ? d.gps : gpsOf(photo),
      tags: [...photo.tags.filter((t) => !hasTag(d.remove ?? [], t)), ...(d.add ?? [])],
      todo: !off && !photo.video && (photo.detection.status === "new" || photo.detection.off),
      changed: uid in this.plan.drafts || uid in this.plan.moves || (this.plan.forget.has(uid) && off) || this.plan.gone.has(uid),
    };
  }

  /** Photos des dossiers ouverts qui changeront. */
  get changed(): string[] {
    return [...this.all.keys()].filter((u) => this.show(u).changed);
  }

  get dirty(): boolean {
    const p = this.plan;
    return (
      Object.keys(p.drafts).length + Object.keys(p.moves).length + p.created.length + Object.keys(p.folderOff).length + p.forget.size + p.gone.size > 0 ||
      this.reordered.length > 0
    );
  }

  // --- modifications : chacune rend un nouveau plan ---

  /** Un dossier après une analyse ou un visage nommé : visages, noms et tags relus ; le reste est inchangé. */
  static refreshed(old: EditView, fresh: EditView): EditView {
    const now = new Map(fresh.photos.map((p) => [p.uid, p]));
    return {
      ...old,
      photos: old.photos.map((p) => {
        const q = now.get(p.uid);
        return q ? { ...p, detection: q.detection, tags: q.tags } : p;
      }),
    };
  }

  /** Le même bureau, avec un autre plan : pour enchaîner deux modifications. */
  on(plan: Plan): Desk {
    return Desk.of(this.root, this.views, plan);
  }

  private with(p: Partial<Plan>): Plan {
    return { ...this.plan, ...p };
  }

  /** Applique un changement à des photos ; ce qui revient à la valeur du fichier n'est plus un changement. */
  edit(uids: string[], change: (s: Shown, d: Draft) => Draft): Plan {
    const drafts = { ...this.plan.drafts };
    for (const uid of uids) {
      const s = this.show(uid);
      const d = { ...drafts[uid], ...change(s, drafts[uid] ?? {}) };
      if (d.date === dateOf(s.photo)) delete d.date;
      if (d.place === (s.photo.place ?? null)) delete d.place;
      if (d.gps !== undefined && showGps(d.gps) === showGps(gpsOf(s.photo))) delete d.gps;
      if (!d.gps || !d.near) delete d.near;
      if (!d.add?.length) delete d.add;
      if (!d.remove?.length) delete d.remove;
      if (Object.keys(d).length) drafts[uid] = d;
      else delete drafts[uid];
    }
    return this.with({ drafts });
  }

  tag(uids: string[], tags: TagRef[], on: boolean): Plan {
    return this.edit(uids, ({ photo }, d) => {
      const others = (list: TagRef[] = []) => list.filter((t) => !hasTag(tags, t));
      const inFile = tags.filter((t) => hasTag(photo.tags, t));
      const notInFile = tags.filter((t) => !hasTag(photo.tags, t));
      return {
        add: [...others(d.add), ...(on ? notInFile : [])],
        remove: [...others(d.remove), ...(on ? [] : photo.tags.filter((t) => hasTag(inFile, t)))],
      };
    });
  }

  /** Range des photos dans un dossier, avant `before` si l'on a choisi une place. */
  move(uids: string[], to: Key, before?: string | null): Plan {
    const chosen = this.folders.flatMap((f) => (this.views[f.key] || f.fresh ? this.list(f.key) : [])).filter((u) => uids.includes(u));
    const moves = { ...this.plan.moves };
    const orders: Plan["orders"] = {};
    for (const [k, o] of Object.entries(this.plan.orders)) orders[k] = o.filter((u) => !uids.includes(u));
    for (const u of chosen) {
      delete moves[u];
      if (this.all.get(u)!.folder_id !== to) moves[u] = to;
    }
    if (before !== undefined) {
      const rest = this.list(to).filter((u) => !uids.includes(u));
      const i = before ? rest.indexOf(before) : -1;
      orders[to] = i < 0 ? [...rest, ...chosen] : [...rest.slice(0, i), ...chosen, ...rest.slice(i)];
    } else if (orders[to]) orders[to] = this.joining(orders[to], to, chosen);
    return this.with({ moves, orders });
  }

  /** Un ordre choisi où entrent des photos sans place choisie : une photo du dossier revient après celle qu'elle suivait,
   * une autre va à la fin. */
  private joining(order: string[], key: Key, uids: string[]): string[] {
    const files = (this.views[key]?.photos ?? []).map((p) => p.uid);
    const back = files.filter((u) => uids.includes(u));
    const out = [...order, ...uids.filter((u) => !back.includes(u))];
    for (const u of back) {
      const previous = files.slice(0, files.indexOf(u)).reverse().find((x) => out.includes(x));
      out.splice(previous ? out.indexOf(previous) + 1 : 0, 0, u);
    }
    return out;
  }

  /** Photos à mettre à la corbeille ; ce qui était préparé pour elles est abandonné. */
  remove(uids: string[]): Plan {
    const out = new Set(uids);
    const others = <T,>(of: Record<string, T>) => Object.fromEntries(Object.entries(of).filter(([u]) => !out.has(u)));
    const orders: Plan["orders"] = {};
    for (const [k, o] of Object.entries(this.plan.orders)) orders[k] = o.filter((u) => !out.has(u));
    return this.with({
      drafts: others(this.plan.drafts),
      moves: others(this.plan.moves),
      orders,
      forget: new Set([...this.plan.forget].filter((u) => !out.has(u))),
      gone: new Set([...this.plan.gone, ...uids]),
    });
  }

  sortByDate(key: Key): Plan {
    const by = (u: string) => this.show(u).date ?? "9999";
    return this.with({ orders: { ...this.plan.orders, [key]: [...this.list(key)].sort((a, b) => by(a).localeCompare(by(b))) } });
  }

  /** Nouveau sous-dossier, avec ces photos. */
  create(uids: string[]): { plan: Plan; key: string } {
    const n = 1 + Math.max(0, ...this.plan.created.map((c) => Number(c.key.slice(4))));
    const key = `new-${n}`;
    const taken = new Set(this.folders.map((f) => f.name.toLowerCase()));
    let name = "Nouveau sous-dossier";
    for (let i = 2; taken.has(name.toLowerCase()); i++) name = `Nouveau sous-dossier ${i}`;
    const plan = this.with({ created: [...this.plan.created, { key, name }] });
    return { key, plan: uids.length ? this.on(plan).move(uids, key) : plan };
  }

  rename(key: Key, name: string): Plan {
    return this.with({ created: this.plan.created.map((c) => (c.key === key ? { ...c, name } : c)) });
  }

  /** Renonce à un sous-dossier à créer : ses photos reviennent d'où elles viennent. */
  discard(key: string): Plan {
    const back = Object.keys(this.plan.moves).filter((u) => this.plan.moves[u] === key);
    let desk = this.on(this.plan);
    for (const u of back) desk = this.on(desk.move([u], this.all.get(u)!.folder_id));
    const { [key]: _order, ...orders } = desk.plan.orders;
    const { [key]: _off, ...folderOff } = desk.plan.folderOff;
    return { ...desk.plan, orders, folderOff, created: desk.plan.created.filter((c) => c.key !== key) };
  }

  detect(uids: string[], off: boolean, forget: string[] = []): Plan {
    const plan = this.edit(uids, () => ({ off }));
    for (const u of uids) {
      // Comme avant : ce n'est plus un changement.
      const bare = this.on({ ...plan, drafts: { ...plan.drafts, [u]: { ...plan.drafts[u], off: undefined } } });
      if (bare.show(u).off === off) {
        const { off: _off, ...rest } = plan.drafts[u];
        if (Object.keys(rest).length) plan.drafts[u] = rest;
        else delete plan.drafts[u];
      }
    }
    return { ...plan, forget: this.forgetting(uids, forget) };
  }

  detectFolder(key: Key, off: boolean, forget: string[] = []): Plan {
    const inside = [...this.all.keys()].filter((u) => this.at(u) === key);
    const drafts = { ...this.plan.drafts };
    for (const u of inside) {
      if (!drafts[u]) continue;
      const { off: _off, ...rest } = drafts[u];
      if (Object.keys(rest).length) drafts[u] = rest;
      else delete drafts[u];
    }
    const folderOff = { ...this.plan.folderOff, [key]: off };
    const f = key === this.root.id ? this.root : this.root.folders.find((x) => x.id === key);
    const { [key]: _mine, ...others } = folderOff;
    const bare = this.on({ ...this.plan, folderOff: others });
    const settled = inside.every((u) => this.all.get(u)!.detection.own === null);
    // Photos de sous-dossiers jamais ouverts : elles suivent le dossier que l'on règle.
    const unseen = off ? [] : [...this.plan.forget].filter((u) => !this.all.has(u));
    const plan = this.with({ drafts, folderOff: bare.folderIsOff(key) === off && settled && (!f || f.off === off) ? others : folderOff });
    return { ...plan, forget: this.forgetting([...inside, ...unseen], forget) };
  }

  /** Ce qui change sur une photo : intitulé, avant, après. */
  describe(uid: string): { what: string; before: string; after: string }[] {
    if (this.plan.gone.has(uid)) return [{ what: "Suppression", before: this.name(this.all.get(uid)!.folder_id) || "Bibliothèque", after: "corbeille" }];
    const s = this.show(uid);
    const { photo } = s;
    const out: { what: string; before: string; after: string }[] = [];
    const add = (what: string, before: string, after: string) => before !== after && out.push({ what, before, after });
    add("Date", showDate(dateOf(photo)), showDate(s.date));
    add("Lieu", photo.place || "aucun", s.place || "aucun");
    add("GPS", showGps(gpsOf(photo)) || "aucun", showGps(s.gps) || "aucun");
    const names = (l: TagRef[]) => l.map((t) => t.name).join(", ") || "aucun";
    add("Tags", names(photo.tags), names(s.tags));
    add("Détection", photo.detection.off ? "coupée" : "activée", s.off ? "coupée" : "activée");
    add("Personnes", photo.detection.names.join(", ") || "aucune", s.names.join(", ") || "aucune");
    add("Dossier", this.name(photo.folder_id), this.name(s.folder));
    return out;
  }

  private forgetting(uids: string[], forget: string[]): Set<string> {
    const out = new Set([...this.plan.forget].filter((u) => !uids.includes(u)));
    for (const u of forget) out.add(u);
    return out;
  }

  /** Abandonne ce qui est préparé pour une photo. */
  revert(uid: string): Plan {
    if (this.plan.gone.has(uid)) {
      const key = this.all.get(uid)!.folder_id;
      const order = this.plan.orders[key];
      return this.with({
        gone: new Set([...this.plan.gone].filter((u) => u !== uid)),
        orders: order ? { ...this.plan.orders, [key]: this.joining(order, key, [uid]) } : this.plan.orders,
      });
    }
    const { [uid]: _gone, ...drafts } = this.plan.drafts;
    const plan = uid in this.plan.moves ? this.move([uid], this.all.get(uid)!.folder_id) : this.plan;
    return { ...plan, drafts, forget: new Set([...this.plan.forget].filter((u) => u !== uid)) };
  }

  /** Ce que l'API attend. */
  body() {
    const targets = [...new Set(Object.values(this.plan.moves))];
    return {
      folder: this.root.id,
      photos: Object.entries(this.plan.drafts).map(([uid, { near: _near, ...d }]) => ({ uid, ...d })),
      new: this.plan.created.map(({ key, name }) => ({ key, name: name.trim() })),
      moves: targets.map((folder) => ({ folder, uids: this.keep(folder) })),
      orders: this.reordered.map((folder) => ({ folder, uids: this.plan.orders[folder] })),
      detection: Object.entries(this.plan.folderOff).map(([k, off]) => ({ folder: k.startsWith("new-") ? k : Number(k), off })),
      forget: [...this.plan.forget].filter((u) => !this.plan.gone.has(u) && (!this.all.has(u) || this.show(u).off)),
      delete: [...this.plan.gone],
    };
  }

  private keep(folder: Key): string[] {
    return Object.keys(this.plan.moves).filter((u) => this.plan.moves[u] === folder);
  }
}
