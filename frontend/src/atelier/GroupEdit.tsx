import { useState } from "react";
import { useKnownTags } from "../library/tags";
import { dateFields, formatGroupDate, groupDate, type Group, type GroupBody, type RetouchOptions } from "./api";
import { badDate, DateInputs } from "./DateInputs";
import { PlaceField } from "./PlaceField";
import type { PlaceValue } from "./PlaceInput";
import { TagZone } from "./TagZone";

/** Modifier un groupe validé (homelab#490) : nom, date, lieu, tags, et la façon de les écrire quand l'EXIF est conservé. Ce
 * qui change vaut pour toutes ses photos, sauf ce qui est saisi sur l'une d'elles. L'EXIF et le cadre ne se changent qu'en
 * annulant la retouche (`onReset`). `onSave` lève une erreur si l'enregistrement est refusé : elle s'affiche ici. */
export function GroupEdit(p: { group: Group; busy: boolean; onSave: (body: GroupBody) => Promise<void>; onCancel: () => void; onReset: () => void }) {
  const g = p.group;
  const typed = g.date_origin === "group" ? g.date : null; // une date héritée est montrée, jamais enregistrée
  const [day, setDay] = useState(() => dateFields(typed));
  const [label, setLabel] = useState(g.label ?? "");
  const [place, setPlace] = useState<PlaceValue>({ place: g.place ?? "", geo: g.geo });
  const [tags, setTags] = useState(g.tags);
  const [writeDate, setWriteDate] = useState(!!g.options?.write_date);
  const [gps, setGps] = useState<RetouchOptions["gps"]>(g.options?.gps ?? "missing");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const known = useKnownTags(true);

  const keeps = g.options?.exif === "keep";
  const date = groupDate(...day);
  const dateBad = badDate(day);
  const inherited = !typed ? g.date : null;
  const name = label.trim().replace(/\s+/g, " ") || null;
  const nameBad = !!name && /[/\\]/.test(name);
  const where = place.place.trim() || null;
  const busy = p.busy || saving;

  const body: GroupBody = {};
  if (name !== g.label) body.label = name;
  if (date !== typed) body.date = date;
  if (where !== g.place || place.geo?.lat !== g.geo?.lat || place.geo?.lon !== g.geo?.lon) {
    body.place = where;
    body.geo = where ? place.geo : null;
  }
  if (tags !== g.tags) body.tags = tags;
  if (g.options && keeps) {
    const write_date = !!date && writeDate;
    if (write_date !== g.options.write_date || gps !== g.options.gps) body.options = { ...g.options, write_date, gps };
  }

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy || dateBad || nameBad) return;
    if (!Object.keys(body).length) return p.onCancel();
    setSaving(true);
    setError(null);
    try {
      await p.onSave(body);
    } catch (err) {
      setError((err as Error).message);
      setSaving(false);
    }
  };

  return (
    <form className="at-gedit" aria-label={`Modifier ${g.name}`} onSubmit={save}>
      <div className="at-gedit-cols">
        <label className="at-field">
          Nom
          <input className="at-input" autoFocus value={label} maxLength={80} autoComplete="off" disabled={busy} placeholder={g.label ? "" : "Obligatoire pour exporter"} onChange={(e) => setLabel(e.target.value)} />
          {nameBad && <span className="error">Pas de « / » ni de « \ » dans le nom.</span>}
        </label>
        <div className="at-field">
          Date de l'événement
          <div className="at-row at-gedit-date">
            <DateInputs value={day} onChange={setDay} ghost={dateFields(inherited)} disabled={busy} />
          </div>
          <span className={dateBad ? "error" : "at-meta"}>
            {dateBad
              ? "Date incomplète ou inconnue : l'année au moins."
              : date
                ? formatGroupDate(date)
                : inherited
                  ? `${formatGroupDate(inherited)}, date de la 1re photo`
                  : "L'année est obligatoire pour exporter."}
          </span>
          {keeps && (
            <label className="at-check" title={date ? undefined : "Saisissez d'abord une date"}>
              <input type="checkbox" checked={!!date && writeDate} disabled={!date || busy} onChange={(e) => setWriteDate(e.target.checked)} />
              Écrire cette date dans les photos
            </label>
          )}
        </div>
        <div className="at-field">
          Lieu
          <PlaceField value={place} onChange={setPlace} disabled={busy} />
          {keeps && (
            <div className="at-row" role="radiogroup" aria-label="Écriture du GPS">
              <label className="at-check">
                <input type="radio" name={`gps-${g.id}`} checked={gps === "missing"} disabled={busy} onChange={() => setGps("missing")} />
                GPS seulement s'il manque
              </label>
              <label className="at-check">
                <input type="radio" name={`gps-${g.id}`} checked={gps === "replace"} disabled={busy} onChange={() => setGps("replace")} />
                Remplacer le GPS
              </label>
            </div>
          )}
        </div>
        <div className="at-field">
          Tags
          <TagZone id={`group-${g.id}`} value={tags} onChange={setTags} known={known} disabled={busy} />
        </div>
      </div>
      {error && <p className="error">{error}</p>}
      <div className="at-row">
        <span className="at-meta at-gedit-note">
          Vaut pour toutes ses photos, sauf ce qui a été saisi à la main sur l'une d'elles. EXIF et cadre :{" "}
          <button type="button" className="at-link" disabled={busy} onClick={p.onReset}>annuler la retouche…</button>
        </span>
        <button type="button" className="btn small" disabled={saving} onClick={p.onCancel}>Annuler</button>
        <button className="btn small primary" disabled={busy || dateBad || nameBad}>{saving ? "Enregistrement…" : "Enregistrer"}</button>
      </div>
    </form>
  );
}
