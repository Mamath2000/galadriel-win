import { useState } from "react";
import { PlaceInput, type PlaceValue } from "../atelier/PlaceInput";
import { MONTHS, photos, type TagRef } from "./api";
import { fieldsOf, hasTag, readDate, readGps, showDate, showGps, type Desk, type Key, type Plan } from "./folderEdit";
import { facesText, OnOff } from "./FolderEditor";
import { TagPicker } from "./TagPicker";
import "../atelier/atelier.css";

/** Valeur commune aux photos ; `undefined` si elles diffèrent. */
function common<T>(values: T[]): T | undefined {
  return values.every((v) => v === values[0]) ? values[0] : undefined;
}

const size = (n: number) => (n > 1e6 ? `${(n / 1e6).toLocaleString("fr-FR", { maximumFractionDigits: 1 })} Mo` : `${Math.ceil(n / 1e3)} Ko`);

/** Colonne de droite : ce qu'on applique aux photos choisies. Une saisie est prise en compte par « Appliquer », Entrée,
 * ou en quittant ses champs. Remonté (`key`) quand la sélection ou l'état des photos change. */
export function EditorPanel(p: {
  desk: Desk;
  uids: string[];
  single: boolean;
  open: Key;
  orderable: boolean;
  busy: boolean;
  onChange: (f: (d: Desk) => Plan, form?: boolean) => void;
  onDetect: (off: boolean) => void;
  onPut: (key: Key | "new") => void;
  onPicking: (on: boolean) => void;
  onClear: () => void;
}) {
  const { desk, uids } = p;
  const all = uids.map((u) => desk.show(u));
  const n = all.length;
  const date = common(all.map((s) => s.date));
  const place = common(all.map((s) => s.place));
  const gps = common(all.map((s) => showGps(s.gps)));
  const off = common(all.map((s) => s.off));

  const [when, setWhen] = useState(() => fieldsOf(date ?? null));
  const [where, setWhere] = useState<PlaceValue>({ place: place ?? "", geo: null });
  const [point, setPoint] = useState(gps ?? "");
  const [picker, setPicker] = useState(false);
  const pick = (on: boolean) => {
    setPicker(on);
    p.onPicking(on);
  };

  const typedDate = readDate(when);
  const newDate = typedDate && typedDate !== date ? typedDate : null;
  const applyDate = () => newDate && p.onChange((d) => d.edit(uids, () => ({ date: newDate })), false);

  const typedPoint = readGps(point);
  const text = where.place.trim();
  const newPlace = text && text !== place ? text : null;
  const newPoint = typedPoint && point !== gps ? typedPoint : null;
  const applyPlace = () => {
    if (!newPlace && !newPoint) return;
    const geo = where.geo;
    p.onChange(
      (d) =>
        d.edit(uids, (s) => ({
          ...(newPlace ? { place: newPlace } : {}),
          // Le point d'une commune ne remplace pas une position déjà dans le fichier.
          ...(newPoint ? { gps: newPoint } : geo && s.photo.lat === null ? { gps: [geo.lat, geo.lon] as [number, number] } : {}),
        })),
      !!geo,
    );
  };
  /** En quittant les champs d'une section, sa saisie est prise en compte. */
  const leave = (apply: () => void) => (e: React.FocusEvent) => {
    if (!e.currentTarget.contains(e.relatedTarget as Node)) apply();
  };
  const field = (k: keyof typeof when) => ({ value: when[k], onChange: (e: { target: { value: string } }) => setWhen({ ...when, [k]: e.target.value }) });

  const tags: { tag: TagRef; on: number }[] = [];
  for (const s of all)
    for (const t of s.tags) {
      const hit = tags.find((x) => hasTag([x.tag], t));
      if (hit) hit.on++;
      else tags.push({ tag: t, on: 1 });
    }
  tags.sort((a, b) => b.on - a.on || a.tag.name.localeCompare(b.tag.name));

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
        {!p.single && <button className="mini" onClick={p.onClear}>Désélectionner</button>}
      </div>

      <section onBlur={leave(applyDate)}>
        <h3>Date <span>{date === undefined ? "plusieurs dates" : showDate(date)}</span></h3>
        <form className="fe-date" onSubmit={(e) => { e.preventDefault(); applyDate(); }}>
          <label>Année<input className="at-input" inputMode="numeric" maxLength={4} {...field("year")} /></label>
          <label>
            Mois
            <select className="at-input" {...field("month")}>
              <option value="">—</option>
              {MONTHS.map((m, i) => <option key={m} value={i + 1}>{m}</option>)}
            </select>
          </label>
          <label>Jour<input className="at-input" inputMode="numeric" maxLength={2} {...field("day")} /></label>
          <label>Heure<input className="at-input" placeholder="15:30" maxLength={5} {...field("time")} /></label>
          <span className={typedDate === undefined ? "error" : "at-meta"}>{typedDate === undefined ? "Date incomplète ou impossible." : "Laissez vide ce que vous ignorez."}</span>
          <button className="mini" disabled={!newDate}>Appliquer</button>
        </form>
        {date !== null && <button className="fe-link" onClick={() => p.onChange((d) => d.edit(uids, () => ({ date: null })))}>Effacer la date</button>}
      </section>

      <section onBlur={leave(applyPlace)}>
        <h3>Lieu <span>{place === undefined ? "plusieurs lieux" : place || "aucun"}</span></h3>
        <PlaceInput label="Lieu" value={where} onChange={setWhere} onEnter={applyPlace} />
        <form className="fe-gps" onSubmit={(e) => { e.preventDefault(); applyPlace(); }}>
          <label>
            Position GPS (facultatif)
            <input className="at-input" placeholder={gps === undefined ? "plusieurs positions" : "45.6286, -1.0281"} value={point} onChange={(e) => setPoint(e.target.value)} />
          </label>
          <button className="mini" disabled={!newPlace && !newPoint}>Appliquer</button>
        </form>
        {typedPoint === undefined && <span className="error">Position illisible : latitude, longitude.</span>}
        <div className="fe-links">
          {place !== null && <button className="fe-link" onClick={() => p.onChange((d) => d.edit(uids, () => ({ place: null })))}>Effacer le lieu</button>}
          {gps !== "" && <button className="fe-link" onClick={() => p.onChange((d) => d.edit(uids, () => ({ gps: null })))}>Effacer la position</button>}
        </div>
      </section>

      <section>
        <h3>Tags</h3>
        <div className="fe-chips">
          {tags.map(({ tag, on }) => (
            <span key={`${tag.category}|${tag.name}`} className={`tag${on < n ? " part" : ""}`}>
              {tag.name}
              {on < n && (
                <>
                  <span className="n">{on}/{n}</span>
                  <button aria-label={`Ajouter ${tag.name} à toutes`} title="Ajouter à toutes" onClick={() => p.onChange((d) => d.tag(uids, [tag], true))}>+</button>
                </>
              )}
              <button aria-label={`Retirer ${tag.name}`} title="Retirer" onClick={() => p.onChange((d) => d.tag(uids, [tag], false))}>×</button>
            </span>
          ))}
          <button className="tag add" onClick={() => pick(true)}>+ Ajouter un tag</button>
        </div>
      </section>

      <section>
        <h3>Détection des personnes</h3>
        <OnOff off={!!off} mixed={off === undefined} disabled={p.busy} onChange={p.onDetect} />
        <span className="at-meta">
          {off === undefined
            ? `Coupée sur ${photos(all.filter((s) => s.off).length).toLowerCase()} sur ${n}.`
            : n === 1
              ? `${facesText(all[0])}.`
              : off
                ? "Ces photos ne sont pas analysées ; les noms gardés ne sont plus réévalués."
                : `${photos(all.filter((s) => s.todo).length)} à analyser.`}
        </span>
      </section>

      <section>
        <h3>Rangement</h3>
        <label className="fe-field">
          Sous-dossier
          <select className="at-input" value={String(p.open)} onChange={(e) => p.onPut(desk.folders.find((f) => String(f.key) === e.target.value)?.key ?? "new")}>
            {desk.folders.map((f) => <option key={f.key} value={String(f.key)}>{f.path ? f.name : f.name || "Archives"}</option>)}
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
            p.onChange((d) => d.on(d.tag(uids, add, true)).tag(uids, remove, false));
          }}
        />
      )}
    </>
  );
}
