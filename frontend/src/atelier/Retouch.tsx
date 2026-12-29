import { useEffect, useRef, useState } from "react";
import { askConfirm } from "../confirm";
import { fmt, photos as nPhotos } from "../library/api";
import { href } from "../router";
import { atelier, formatGroupDate, optionsText, type AtelierPhoto, type Group, type LotDetail } from "./api";
import "./atelier.css";
import { rememberLot, TileImage, WaitingNote } from "./Mosaic";
import { OptionsDialog } from "./OptionsDialog";
import { Steps } from "./Steps";
import { checkAllQuestion, Verify } from "./Verify";

/** Atelier, étape 3 : on retouche groupe par groupe (homelab#487). Sans groupe : choisir lequel. Tant que la retouche
 * d'un groupe n'a pas commencé (options choisies et une photo validée), l'ouvrir demande ses options. */
export function Retouch({ id, group, n }: { id: string; group?: string; n?: number }) {
  const [data, setData] = useState<LotDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [begun, setBegun] = useState<string | null>(null); // options validées à l'instant : on retouche
  const target = data?.groups.find((g) => g.id === group);
  const retouching = !!group && (begun === group || !!target?.started);
  const stale = useRef(false);
  const [busy, setBusy] = useState(false);
  const checkAll = async (g: Group) => {
    if (!(await askConfirm(checkAllQuestion(g.unchecked)))) return;
    setBusy(true);
    setError(null);
    try {
      const { failed } = await atelier.checkGroup(g.id);
      if (failed.length) setError(`${failed.length} photo(s) non validée(s) : ${failed[0].error}`);
      setData(await atelier.lot(id));
    } catch (e) {
      setError((e as Error).message);
    }
    setBusy(false);
  };
  useEffect(() => {
    if (retouching) {
      stale.current = true; // la retouche lit et modifie le groupe elle-même
      return;
    }
    let live = true;
    rememberLot(id);
    if (stale.current) setData(null); // revenu de la retouche : jamais d'état dépassé
    stale.current = false;
    setBegun(null); // rien de validé depuis : les options seront redemandées
    setError(null);
    atelier
      .lot(id)
      .then((r) => {
        if (!live) return;
        setData(r);
        if (r.plan_error) setError(`plan.json illisible, à corriger à la main : ${r.plan_error}`);
      })
      .catch((e) => live && setError((e as Error).message));
    return () => {
      live = false;
    };
  }, [id, group, retouching]);

  if (retouching) return <Verify key={group} id={id} group={group} n={n} />;
  if (!data) return <><Steps current="edit" lotId={id} />{error && <main className="page"><p className="error">{error}</p></main>}</>;

  const byId = new Map(data.photos.map((p) => [p.id, p]));
  const waiting = data.photos.filter((p) => p.waiting).length;
  const left = data.groups.filter((g) => g.unchecked > 0).length;
  return (
    <>
      <Steps current="edit" lotId={id} />
      <main className="at-groups">
        <header className="at-row">
          <a className="btn small" href={href({ name: "atelier-lot", id })}>← Trier et grouper</a>
          <div className="at-grow">
            <h1>{left > 0 ? "Quel groupe retoucher ?" : "Groupes du lot"}</h1>
            <span className="at-meta">
              Lot {data.lot.name} · {data.groups.length > 1 ? `${fmt(data.groups.length)} groupes` : `${data.groups.length} groupe`}
              {data.groups.length > 0 && left === 0 && " · tous validés"}
            </span>
          </div>
          {data.groups.length > 0 && left === 0 && <a className="btn primary" href={href({ name: "atelier-group" })}>Groupes →</a>}
        </header>
        {error && <p className="error">{error}</p>}
        {group && !target && <p className="error">Ce groupe n'existe plus ou n'a aucune photo dans ce lot.</p>}
        {waiting > 0 && <p className="at-meta"><WaitingNote n={waiting} /></p>}
        {data.groups.length === 0 && !waiting && (
          <div className="notice">
            Aucune photo à retoucher dans ce lot. <a href={href({ name: "atelier-lot", id })}>Trier le lot</a>
          </div>
        )}
        <div className="at-groups-grid">
          {data.groups.map((g) => <Card key={g.id} id={id} g={g} busy={busy} onCheckAll={() => void checkAll(g)} photos={g.photos.map((x) => byId.get(x)).filter((p): p is AtelierPhoto => !!p)} />)}
        </div>
      </main>
      {target && (
        <OptionsDialog
          key={target.id}
          group={target}
          preset={data.lot.preset}
          identify={data.identify}
          onClose={() => location.replace(href({ name: "atelier-edit", id }))}
          onStarted={() => setBegun(target.id)}
        />
      )}
    </>
  );
}

function Card({ id, g, photos, busy, onCheckAll }: { id: string; g: Group; photos: AtelierPhoto[]; busy: boolean; onCheckAll: () => void }) {
  const total = g.photos.length;
  const done = total - g.unchecked;
  const next = photos.findIndex((p) => p.state === "todo");
  const state = !g.started ? "À retoucher" : g.unchecked ? `${fmt(done)} / ${fmt(total)} validées` : "Validé";
  return (
    <section className="at-groupcard" aria-label={g.name}>
      <div className="at-groupcard-cover" aria-hidden="true">
        {[0, 1, 2, 3, 4].map((i) => <div key={i}>{photos[i] && <TileImage photo={photos[i]} />}</div>)}
      </div>
      <div className="at-groupcard-body">
        <div className="at-row">
          <h2>{g.name}</h2>
          <span className={`at-temp${g.started && !g.unchecked ? " on" : ""}`}>{state}</span>
        </div>
        <span className="at-meta">
          {[nPhotos(total), g.date ? formatGroupDate(g.date) : "sans date", g.lots > 1 ? `${g.lots} lots` : null, g.started && g.options ? optionsText(g.options) : null]
            .filter(Boolean)
            .join(" · ")}
        </span>
        <div className="at-bar thin" role="img" aria-label={`${done} validées sur ${total}`}>
          <div style={{ width: `${total ? (done / total) * 100 : 0}%` }} />
        </div>
        {g.options && g.unchecked > 0 && (
          <button className="btn" disabled={busy} title="Pour les photos qu'on ne retouche pas" onClick={onCheckAll}>Valider tout le groupe</button>
        )}
        <a className={`btn${g.started ? "" : " primary"}`} href={href({ name: "atelier-edit", id, group: g.id })}>
          {!g.started ? "Commencer la retouche…" : !g.unchecked ? "Revoir" : next >= 0 && g.lots === 1 ? `Reprendre à la photo ${next + 1}` : "Reprendre"}
        </a>
      </div>
    </section>
  );
}
