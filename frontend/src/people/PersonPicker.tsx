import { useState } from "react";
import { useKnownTags } from "../library/tags";
import { people as api, type PersonInfo, type Who } from "./api";

const SHOWN = 24;

/** Choisir une personne, ou en créer une : un seul champ filtre les noms connus et sert à saisir un nouveau nom. Les
 * tags de personne déjà posés dans la photothèque sont proposés aussi. */
export function PersonPicker(p: { ask: string; people: PersonInfo[]; busy: boolean; onPick: (who: Who) => void }) {
  const known = useKnownTags();
  const [query, setQuery] = useState("");
  const q = query.trim().toLowerCase();
  const has = (name: string) => name.toLowerCase().includes(q);
  const faces = p.people.filter((x) => has(x.name));
  const names = new Set(p.people.map((x) => x.name.toLowerCase()));
  const tags = known.filter((t) => t.category === "person" && !names.has(t.name.toLowerCase()) && has(t.name));
  const exact = [...p.people, ...tags].find((x) => x.name.toLowerCase() === q);
  const invalid = /[|,]/.test(query);
  const submit = () => {
    if (!q || invalid || p.busy) return;
    const person = p.people.find((x) => x.name.toLowerCase() === q);
    p.onPick(person ? { person: person.id } : { name: exact?.name ?? query.trim() });
  };
  return (
    <form
      className="ppl-picker"
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
    >
      <label>
        {p.ask}
        <input className="tp-input" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Un nom, connu ou nouveau" maxLength={100} autoFocus />
      </label>
      {q && !exact && (
        <button className="btn primary" disabled={p.busy || invalid}>
          Créer « {query.trim()} »
        </button>
      )}
      {invalid && <span className="error">Un nom ne peut contenir ni virgule ni barre verticale.</span>}
      <div className="ppl-chips">
        {faces.slice(0, SHOWN).map((x) => (
          <button type="button" key={x.id} className="tp-chip ppl-chip" disabled={p.busy} onClick={() => p.onPick({ person: x.id })}>
            <img src={api.image(x.face)} alt="" width={30} height={30} />
            {x.name}
          </button>
        ))}
        {tags.slice(0, SHOWN).map((t) => (
          <button type="button" key={t.name} className="tp-chip" disabled={p.busy} onClick={() => p.onPick({ name: t.name })}>
            {t.name} <small>{t.count}</small>
          </button>
        ))}
      </div>
    </form>
  );
}
