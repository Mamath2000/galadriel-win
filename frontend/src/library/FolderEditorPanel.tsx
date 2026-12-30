import { useEffect, useRef, useState } from "react";
import { PlaceInput, type PlaceValue } from "../atelier/PlaceInput";
import { PhotoPeople, type PhotoFaces } from "../people/PhotoFaces";
import { MONTHS, photos, type TagRef } from "./api";
import { dayOf, fieldsOf, hasTag, readDate, readGps, readTime, showDate, showGps, timeOf, withDay, type Desk, type Key, type Plan } from "./folderEdit";
import { OnOff } from "./FolderEditor";
import { facesText, Mark, type MarkKey, type MarkState } from "./folderMarks";
import { MapIcon, pickPosition } from "./PositionPicker";
import { TagPicker } from "./TagPicker";
import "../atelier/atelier.css";

/** Une donnée sur les photos choisies : absente partout, la même partout, ou différente (`missing` : photos sans elle). */
type Common = { kind: "none" | "same" | "mixed"; value: string | null; missing: number };

function common(values: (string | null)[]): Common {
  const missing = values.filter((v) => !v).length;
  if (missing === values.length) return { kind: "none", value: null, missing };
  return values.every((v) => v === values[0]) ? { kind: "same", value: values[0], missing } : { kind: "mixed", value: null, missing };
}

/** « Différentes : 13:30 – 15:49 ; 2 sans heure ». */
function differ(what: string, values: (string | null)[], show: ((v: string) => string) | null, without: string): string {
  const given = [...new Set(values.filter((v): v is string => !!v))].sort();
  const range = show && given.length > 1 ? ` : ${show(given[0])} – ${show(given[given.length - 1])}` : "";
  const missing = values.filter((v) => !v).length;
  return `${given.length > 1 ? `${what}${range}` : `${show ? show(given[0]) : given[0]} sur ${values.length - missing}`}${missing ? ` ; ${missing} ${without}` : ""}`;
}

/** Position copiée : gardée d'une photo, d'une sélection ou d'un dossier à l'autre. */
let copied: [number, number] | null = null;

const Icon = (p: { children: React.ReactNode }) => (
  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    {p.children}
  </svg>
);

/** Une donnée du panneau : absente partout, elle se saisit tout de suite ; sinon on la lit, et le crayon la modifie. */
function Field(p: {
  mark?: MarkKey;
  state?: MarkState;
  title: string;
  kind: Common["kind"];
  text: React.ReactNode;
  tools?: React.ReactNode; // boutons à côté du crayon
  view?: React.ReactNode; // sous le titre, quand on ne modifie pas
  children: (close: (() => void) | null) => React.ReactNode;
}) {
  const [edit, setEdit] = useState(p.kind === "none");
  const [asked, setAsked] = useState(false); // ouvert au crayon : le premier champ prend la main
  const box = useRef<HTMLElement>(null);
  useEffect(() => {
    if (asked) box.current?.querySelector<HTMLElement>("input, select")?.focus();
  }, [asked]);
  const open = edit || p.kind === "none";
  const close = () => {
    setEdit(false);
    setAsked(false);
  };
  return (
    <section ref={box} onSubmit={close}>
      <div className={`fe-field-head${p.tools && p.kind !== "none" ? " wide" : ""}`}>
        {p.mark && <Mark of={p.mark} state={p.state ?? (p.kind === "none" ? "no" : "on")} />}
        <h3>{p.title}</h3>
        <span className={`fe-value ${p.kind}`}>{p.text}</span>
        {p.tools}
        {!open && (
          <button className="fe-pencil" aria-label={`Modifier : ${p.title}`} title="Modifier" onClick={() => { setEdit(true); setAsked(true); }}>
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M4 20h4L19 9l-4-4L4 16z" />
              <path d="M13.5 6.5l4 4" />
            </svg>
          </button>
        )}
      </div>
      {open ? p.children(p.kind === "none" ? null : close) : p.view}
    </section>
  );
}

/** Saisie d'une donnée : prise en compte par « Appliquer », Entrée, ou en quittant ses champs. */
function Form(p: {
  ready: boolean; // la saisie est valable et change quelque chose
  onApply: () => void;
  close: (() => void) | null;
  clear?: { label: string; run: () => void };
  note?: string;
  error?: string;
  children: (submit: () => void) => React.ReactNode;
}) {
  const done = useRef(false);
  const form = useRef<HTMLFormElement>(null);
  const apply = () => p.ready && !done.current && p.onApply();
  const leave = () => {
    done.current = true; // fermer retire les champs : ce n'est pas les quitter
    p.close?.();
  };
  const enter = () => {
    if (!p.ready) return;
    apply();
    if (p.close) leave();
  };
  return (
    <form
      ref={form}
      className="fe-form"
      onSubmit={(e) => { e.preventDefault(); enter(); }}
      onBlur={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node)) apply(); }}
      onKeyDown={(e) => { if (e.key === "Escape" && p.close) { e.stopPropagation(); leave(); } }}
    >
      {p.children(() => p.ready && form.current?.requestSubmit())}
      {(p.error || p.note) && <span className={p.error ? "error" : "at-meta"}>{p.error ?? p.note}</span>}
      <div className="fe-links">
        <button className="mini" disabled={!p.ready}>Appliquer</button>
        {p.close && <button type="button" className="mini" onClick={leave}>Annuler</button>}
        {p.clear && <button type="button" className="fe-link" onClick={p.clear.run}>{p.clear.label}</button>}
      </div>
    </form>
  );
}

function DateForm(p: { day: string | null; keepsTime: boolean; onApply: (day: string) => void; close: (() => void) | null; clear?: () => void }) {
  const [when, setWhen] = useState(() => fieldsOf(p.day));
  const typed = readDate(when);
  const field = (k: keyof typeof when) => ({ value: when[k], onChange: (e: { target: { value: string } }) => setWhen({ ...when, [k]: e.target.value }) });
  return (
    <Form
      ready={!!typed && typed !== p.day}
      onApply={() => typed && p.onApply(typed)}
      close={p.close}
      clear={p.clear && { label: "Effacer la date", run: p.clear }}
      error={typed === undefined ? "Date incomplète ou impossible." : undefined}
      note={p.keepsTime ? (typed && typed.length < 10 ? "Sans le jour, l'heure sera effacée." : "Chaque photo garde son heure.") : "Laissez vide ce que vous ignorez."}
    >
      {() => (
        <div className="fe-date">
          <label>Année<input className="at-input" inputMode="numeric" maxLength={4} {...field("year")} /></label>
          <label>
            Mois
            <select className="at-input" {...field("month")}>
              <option value="">—</option>
              {MONTHS.map((m, i) => <option key={m} value={i + 1}>{m}</option>)}
            </select>
          </label>
          <label>Jour<input className="at-input" inputMode="numeric" maxLength={2} {...field("day")} /></label>
        </div>
      )}
    </Form>
  );
}

function TextForm<T>(p: {
  label: string;
  hint: string;
  value: string;
  read: (text: string) => T | null | undefined;
  wrong: string;
  note?: string;
  onApply: (v: T) => void;
  close: (() => void) | null;
  clear?: { label: string; run: () => void };
}) {
  const [text, setText] = useState(p.value);
  const typed = p.read(text);
  return (
    <Form ready={!!typed && text.trim() !== p.value} onApply={() => typed && p.onApply(typed)} close={p.close} clear={p.clear} error={typed === undefined ? p.wrong : undefined} note={p.note}>
      {() => <input className="at-input" aria-label={p.label} placeholder={p.hint} value={text} onChange={(e) => setText(e.target.value)} />}
    </Form>
  );
}

function PlaceForm(p: { place: string; onApply: (v: PlaceValue) => void; close: (() => void) | null; clear?: () => void }) {
  const [where, setWhere] = useState<PlaceValue>({ place: p.place, geo: null });
  const text = where.place.trim();
  return (
    <Form
      ready={!!text && (text !== p.place || !!where.geo)}
      onApply={() => p.onApply({ place: text, geo: where.geo })}
      close={p.close}
      clear={p.clear && { label: "Effacer le lieu", run: p.clear }}
      note="Un lieu proposé donne aussi sa position aux photos qui n'en ont pas."
    >
      {(submit) => <PlaceInput label="Lieu" value={where} onChange={setWhere} onEnter={submit} />}
    </Form>
  );
}

const size = (n: number) => (n > 1e6 ? `${(n / 1e6).toLocaleString("fr-FR", { maximumFractionDigits: 1 })} Mo` : `${Math.ceil(n / 1e3)} Ko`);

/** Colonne de droite : ce que portent les photos choisies, et ce qu'on leur applique. Remonté (`key`) quand la sélection
 * change, ou l'état des photos autrement que par une saisie faite ici. */
export function EditorPanel(p: {
  desk: Desk;
  uids: string[];
  single: boolean;
  open: Key;
  orderable: boolean;
  busy: boolean;
  faces: PhotoFaces | null; // visages de la photo en grand
  known: string[]; // personnes déjà identifiées dans le dossier
  onFavour: () => void; // chercher d'abord parmi elles qui est sur la photo en grand
  accepted: string; // ce qui accepte leurs noms sûrs
  analyzing: boolean;
  onAnalyze: (uids: string[]) => void;
  onChange: (f: (d: Desk) => Plan, form?: boolean) => void;
  onDetect: (off: boolean) => void;
  onPut: (key: Key | "new") => void;
  onRemove: () => void;
  onPicking: (on: boolean) => void;
}) {
  const { desk, uids } = p;
  const all = uids.map((u) => desk.show(u));
  const n = all.length;
  const dates = all.map((s) => dayOf(s.date));
  const times = all.map((s) => timeOf(s.date));
  const places = all.map((s) => s.place || null);
  const points = all.map((s) => showGps(s.gps) || null);
  const [date, time, place, gps] = [dates, times, places, points].map(common);
  const dayless = all.filter((s) => (s.date?.length ?? 0) < 10).length; // sans jour précis : pas d'heure possible
  const cuts = all.filter((s) => s.off).length;
  const todo = all.filter((s) => s.todo);
  const ready = todo.filter((s) => !s.photo.detection.off).map((s) => s.photo.uid); // coupée dans les fichiers : enregistrer d'abord
  const seen = p.faces && !cuts && p.faces.look?.status === "done" ? p.faces.look.faces.filter((f) => !f.excluded) : [];
  const unsure = seen.filter((f) => f.state === null || f.state === "guess");
  const among = p.faces?.among;
  const hits = among ? unsure.filter((f) => f.person && among.includes(f.person.id)).length : 0;
  const people = new Map<string, number>();
  for (const s of all) for (const name of s.names) people.set(name, (people.get(name) ?? 0) + 1);

  const [clip, setClip] = useState(copied);
  const copy = () => {
    copied = all[0].gps;
    setClip(copied);
  };
  const locate = (point: [number, number]) => p.onChange((d) => d.edit(uids, () => ({ gps: point, near: false })));
  const pickOnMap = async () => {
    const at = all.find((s) => s.gps)?.gps;
    p.onPicking(true);
    const v = await pickPosition({ at: at ? { lat: at[0], lon: at[1] } : null });
    p.onPicking(false);
    if (v) locate([v.geo.lat, v.geo.lon]);
  };
  const isCopied = !!clip && gps.value === showGps(clip);

  const [picker, setPicker] = useState(false);
  const pick = (on: boolean) => {
    setPicker(on);
    p.onPicking(on);
  };

  const tags: { tag: TagRef; on: number }[] = [];
  for (const s of all)
    for (const t of s.tags) {
      const hit = tags.find((x) => hasTag([x.tag], t));
      if (hit) hit.on++;
      else tags.push({ tag: t, on: 1 });
    }
  tags.sort((a, b) => b.on - a.on || a.tag.name.localeCompare(b.tag.name));

  const tagKind: Common["kind"] = !tags.length ? "none" : tags.every((t) => t.on === n) ? "same" : "mixed";

  const changed = uids.filter((u) => u in desk.plan.drafts || u in desk.plan.moves || desk.plan.forget.has(u));
  const order = desk.list(p.open);
  const first = order.findIndex((u) => uids.includes(u));
  const last = order.length - 1 - [...order].reverse().findIndex((u) => uids.includes(u));
  const block = last - first + 1 === n; // photos voisines : elles avancent ou reculent d'un rang
  const at = (before: string | null) => p.onChange((d) => d.move(uids, p.open, before));
  const one = all[0].photo;

  return (
    <>
      <div className="fe-scope">
        <h2>{p.single ? "Cette photo" : `${photos(n)} ${n > 1 ? "sélectionnées" : "sélectionnée"}`}</h2>
        {changed.length > 0 && (
          <button className="mini" onClick={() => p.onChange((d) => changed.reduce((x, u) => x.on(x.revert(u)), d).plan)}>
            Rétablir
          </button>
        )}
        <button className="mini danger" disabled={p.busy} title={`${n > 1 ? "Ces photos iront" : "Cette photo ira"} à la corbeille à l'enregistrement, avec RAW et XMP`} onClick={p.onRemove}>
          Supprimer
        </button>
      </div>

      <Field mark="date" title="Date" kind={date.kind} text={date.kind === "none" ? "aucune" : date.value ? showDate(date.value) : differ("Différentes", dates, showDate, "sans date")}>
        {(close) => (
          <DateForm
            key={dates.join()}
            day={date.value}
            keepsTime={time.kind !== "none"}
            onApply={(day) => p.onChange((d) => d.edit(uids, (s) => ({ date: withDay(s.date, day) })), false)}
            close={close}
            clear={date.kind === "none" ? undefined : () => p.onChange((d) => d.edit(uids, () => ({ date: null })))}
          />
        )}
      </Field>

      <Field mark="time" title="Heure" kind={time.kind} text={time.kind === "none" ? "aucune" : (time.value ?? differ("Différentes", times, (t) => t, "sans heure"))}>
        {(close) =>
          dayless === n ? (
            <span className="at-meta">Il faut d'abord une date avec le jour.</span>
          ) : (
            <TextForm
              key={times.join()}
              label="Heure"
              hint="15:30"
              value={time.value ?? ""}
              read={readTime}
              wrong="Heure illisible : 15:30."
              note={dayless ? `Sans effet sur ${dayless > 1 ? `les ${dayless} photos` : "la photo"} dont le jour manque.` : n > 1 ? "La même heure pour toutes." : undefined}
              onApply={(t) => p.onChange((d) => d.edit(uids, (s) => (s.date && s.date.length >= 10 ? { date: `${s.date.slice(0, 10)} ${t}` } : {})), false)}
              close={close}
              clear={time.kind === "none" ? undefined : { label: "Effacer l'heure", run: () => p.onChange((d) => d.edit(uids, (s) => (s.date && s.date.length > 10 ? { date: s.date.slice(0, 10) } : {}))) }}
            />
          )
        }
      </Field>

      <Field
        mark="gps"
        title="Position GPS"
        kind={gps.kind}
        text={gps.kind === "none" ? "aucune" : (gps.value ?? differ("Différentes", points, null, "sans position"))}
        tools={
          <>
            {gps.value && (
              <button className={`fe-pencil${isCopied ? " on" : ""}`} aria-label="Copier la position" title={isCopied ? "Position copiée : choisissez d'autres photos pour la coller" : "Copier la position"} onClick={copy}>
                <Icon>{isCopied ? <path d="M5 12.5l4.5 4.5L19 7.5" /> : <path d="M9 9h11v11H9zM15 5V4H4v11h1" />}</Icon>
              </button>
            )}
            {clip && !isCopied && (
              <button className="fe-pencil" aria-label={`Coller la position ${showGps(clip)}`} title={`Coller la position ${showGps(clip)}${n > 1 ? ` sur les ${n} photos` : ""}`} onClick={() => locate(clip)}>
                <Icon><path d="M9 5H5v16h14V5h-4M9 3h6v4H9zM12 10v7M9 14l3 3 3-3" /></Icon>
              </button>
            )}
            <button className="fe-pencil" aria-label="Choisir la position sur la carte" title="Choisir la position sur la carte" onClick={() => void pickOnMap()}>
              <MapIcon />
            </button>
          </>
        }
      >
        {(close) => (
          <TextForm
            key={points.join()}
            label="Position GPS : latitude, longitude"
            hint="45.6286, -1.0281"
            value={gps.value ?? ""}
            read={readGps}
            wrong="Position illisible : latitude, longitude."
            note="Latitude, longitude. Choisir un lieu ci-dessous la remplit."
            onApply={(point) => p.onChange((d) => d.edit(uids, () => ({ gps: point, near: false })), false)}
            close={close}
            clear={gps.kind === "none" ? undefined : { label: "Effacer la position", run: () => p.onChange((d) => d.edit(uids, () => ({ gps: null }))) }}
          />
        )}
      </Field>

      <Field title="Nom du lieu" kind={place.kind} text={place.kind === "none" ? "aucun" : (place.value ?? differ("Différents", places, null, "sans lieu"))}>
        {(close) => (
          <PlaceForm
            key={places.join("|")}
            place={place.value ?? ""}
            onApply={({ place: text, geo }) =>
              p.onChange(
                (d) =>
                  // Le point d'une commune ne remplace ni la position du fichier, ni une position saisie.
                  d.edit(uids, (s, draft) => ({ place: text, ...(geo && (!s.gps || draft.near) ? { gps: [geo.lat, geo.lon] as [number, number], near: true } : {}) })),
                false,
              )
            }
            close={close}
            clear={place.kind === "none" ? undefined : () => p.onChange((d) => d.edit(uids, () => ({ place: null })))}
          />
        )}
      </Field>

      <Field
        mark="people"
        state={cuts === n ? "cut" : todo.length === n ? "no" : "on"}
        title="Détection des personnes"
        kind={cuts && cuts < n ? "mixed" : "same"}
        text={cuts === n ? "coupée" : cuts ? `coupée sur ${cuts} des ${n} photos` : "activée"}
        tools={
          seen.length > 0 && (
            <button
              className={`fe-pencil${among ? " on" : ""}`}
              aria-label="Chercher parmi les personnes du dossier"
              title={
                !p.known.length
                  ? "Personne n'est encore identifié dans ce dossier"
                  : !unsure.length
                    ? "Tous les visages de cette photo ont déjà un nom sûr"
                    : "Chercher de nouveau qui est sur cette photo, parmi les personnes du dossier d'abord. Les noms confirmés ou sûrs ne changent pas."
              }
              disabled={p.busy || p.analyzing || !p.known.length || !unsure.length}
              onClick={p.onFavour}
            >
              <Icon><path d="M20 11a8 8 0 0 0-14.3-4L4 9M4 4v5h5M4 13a8 8 0 0 0 14.3 4L20 15M20 20v-5h-5" /></Icon>
            </button>
          )
        }
      >
        {(close) => (
          <div className="fe-links">
            <OnOff off={cuts === n} mixed={cuts > 0 && cuts < n} disabled={p.busy} onChange={p.onDetect} />
            {close && <button className="mini" onClick={close}>Annuler</button>}
          </div>
        )}
      </Field>
      <div className="fe-under">
        <span className="at-meta">
          {n === 1
            ? `${facesText(all[0])}.`
            : [
                todo.length ? `${todo.length} à analyser` : cuts === n ? "Ces photos ne sont pas analysées" : cuts ? "Les autres sont analysées" : "Toutes analysées",
                people.size ? `identifiés : ${[...people].sort((a, b) => b[1] - a[1]).map(([name, on]) => `${name} (${on})`).join(", ")}` : "",
              ].filter(Boolean).join(" ; ") + "."}
        </span>
        {ready.length > 0 && (
          <button className="btn" disabled={p.busy || p.analyzing} onClick={() => p.onAnalyze(ready)}>
            {p.analyzing ? "Analyse en cours…" : n === 1 ? "Analyser cette photo" : `Analyser ${photos(ready.length).toLowerCase()}`}
          </button>
        )}
        {todo.length > ready.length && <span className="at-meta">{ready.length ? `${todo.length - ready.length} de plus après « Enregistrer »` : "Analyse possible après « Enregistrer »"} : leur détection était coupée.</span>}
        {p.faces && !cuts && (p.faces.error || (p.faces.look?.status === "done" && p.faces.look.faces.length > 0)) && (
          <>
            {among && unsure.length > 0 && (
              <span className="at-meta" role="status">
                {hits ? `${hits > 1 ? `${hits} noms proposés` : "1 nom proposé"} parmi les personnes du dossier, à confirmer.` : "Aucune personne du dossier ne ressemble aux visages sans nom sûr."}
              </span>
            )}
            <PhotoPeople faces={p.faces} accepted={p.accepted} first={p.known} />
            <span className="at-meta">Un nom accepté est écrit tout de suite, sans attendre « Enregistrer ». Il s'annule dans Personnes.</span>
          </>
        )}
      </div>

      <Field
        mark="tags"
        title="Tags"
        kind={tagKind}
        text={tagKind === "none" ? "aucun" : tagKind === "mixed" ? "différents selon les photos" : ""}
        view={
          <div className="fe-chips">
            {tags.map(({ tag, on }) => (
              <span key={`${tag.category}|${tag.name}`} className={`tag${on < n ? " part" : ""}`}>
                {tag.name}
                {on < n && <span className="n">{on}/{n}</span>}
              </span>
            ))}
          </div>
        }
      >
        {(close) => (
          <div className="fe-chips">
            {tags.map(({ tag, on }) => (
              <span key={`${tag.category}|${tag.name}`} className={`tag${on < n ? " part" : ""}`}>
                {tag.name}
                {on < n && (
                  <>
                    <span className="n">{on}/{n}</span>
                    <button aria-label={`Ajouter ${tag.name} à toutes`} title="Ajouter à toutes" onClick={() => p.onChange((d) => d.tag(uids, [tag], true), false)}>+</button>
                  </>
                )}
                <button aria-label={`Retirer ${tag.name}`} title="Retirer" onClick={() => p.onChange((d) => d.tag(uids, [tag], false), false)}>×</button>
              </span>
            ))}
            <button className="tag add" onClick={() => pick(true)}>+ Ajouter un tag</button>
            {close && <button className="mini" onClick={close}>Terminé</button>}
          </div>
        )}
      </Field>

      <section>
        <h3>Rangement</h3>
        <label className="fe-field">
          Sous-dossier
          <select className="at-input" value={String(p.open)} onChange={(e) => p.onPut(desk.folders.find((f) => String(f.key) === e.target.value)?.key ?? "new")}>
            {desk.folders.map((f) => <option key={f.key} value={String(f.key)}>{f.path ? f.name : f.name || "Bibliothèque"}</option>)}
            <option value="new">Nouveau sous-dossier…</option>
          </select>
        </label>
        {p.orderable && order.length > 1 && (
          <div className="fe-links" role="group" aria-label="Place dans le dossier">
            <button className="mini" disabled={block && first === 0} onClick={() => at(order.find((u) => !uids.includes(u)) ?? null)}>Au début</button>
            <button className="mini" disabled={!block || first === 0} onClick={() => at(order[first - 1])}>Avancer</button>
            <button className="mini" disabled={!block || last === order.length - 1} onClick={() => at(order[last + 2] ?? null)}>Reculer</button>
            <button className="mini" disabled={block && last === order.length - 1} onClick={() => at(null)}>À la fin</button>
          </div>
        )}
      </section>

      {n === 1 && (
        <section>
          <h3>Fichier</h3>
          <div className="fe-file">
            {one.name}
            <br />
            {[one.width && one.height ? `${one.width} × ${one.height}` : "", size(one.size)].filter(Boolean).join(", ")}
          </div>
        </section>
      )}

      {picker && (
        <TagPicker
          busy={false}
          target={`Pour ${photos(n).toLowerCase()}`}
          note="Rien n'est écrit avant « Enregistrer »."
          current={tags.filter((t) => t.on === n).map((t) => t.tag)}
          onClose={() => pick(false)}
          onSubmit={(add, remove) => {
            pick(false);
            p.onChange((d) => d.on(d.tag(uids, add, true)).tag(uids, remove, false), false);
          }}
        />
      )}
    </>
  );
}
