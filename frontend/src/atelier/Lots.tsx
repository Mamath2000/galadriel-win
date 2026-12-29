import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { fmt, photos } from "../library/api";
import { Tile } from "../library/Tile";
import { href, type Route } from "../router";
import { atelier, type InboxLot, type LotOrigin, type LotSummary, type OpenJob, type OpenResult } from "./api";
import "./atelier.css";
import { rememberLot } from "./Mosaic";
import { LotPreview } from "./LotPreview";
import { JobBar, useJobs } from "./jobs";
import { Steps } from "./Steps";
import { PeopleJob } from "../people/AtelierFaces";
import { hostProcessInbox, inHost, useServerInbox, type ServerInbox } from "../library/hostWindow";

/** Atelier, étape 1 : analyse de la boîte d'arrivée, puis les lots de l'atelier (un par mois et par dossier) avec leur
 * avancement ; on y choisit le lot à traiter. */
export function Lots() {
  const [inbox, setInbox] = useState<InboxLot[] | null>(null);
  const [lots, setLots] = useState<LotSummary[] | null>(null);
  const [planError, setPlanError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [kick, setKick] = useState(0); // relire les ouvertures en cours tout de suite
  const [opened, setOpened] = useState<{ ids: string[]; result: OpenResult } | null>(null);
  const [starting, setStarting] = useState(false);
  const [note, setNote] = useState<string | null>(null);

  const refresh = useCallback(() => {
    atelier.inbox().then(setInbox).catch((e) => setError((e as Error).message));
    atelier
      .arrivals() // photos reçues du serveur : rangées à leur date avant d'afficher les lots
      .catch(() => undefined)
      .then(() => atelier.lots())
      .then((r) => {
        setLots(r.lots);
        setPlanError(r.plan_error);
      })
      .catch((e) => setError((e as Error).message));
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  // Arrivées Syncthing : relues plus souvent tant que des fichiers sont en cours de réception.
  const receiving = inbox?.reduce((n, l) => n + l.pending.length, 0) ?? 0;
  useEffect(() => {
    const t = window.setInterval(() => atelier.inbox().then(setInbox).catch(() => {}), receiving ? 4000 : 15000);
    return () => window.clearInterval(t);
  }, [receiving]);

  // GalWin : les lots arrivent aussi du serveur, par Syncthing (homelab#507) ; relus toutes les 15 s.
  useEffect(() => {
    if (!inHost()) return;
    const t = window.setInterval(refresh, 15000);
    return () => window.clearInterval(t);
  }, [refresh]);
  const [asking, setAsking] = useState(false);
  const [asked, setAsked] = useState(0); // relire l'état du serveur tout de suite
  const server = useServerInbox(asked);
  const processNow = async () => {
    const processInbox = hostProcessInbox();
    if (!processInbox) return;
    setAsking(true);
    const answer = await processInbox();
    setAsking(false);
    setNote(answer.message);
    setAsked((n) => n + 1);
    if (answer.ok) window.setTimeout(refresh, 5000);
  };

  // Analyse en tâche de fond (homelab#475, #481) : compte rendu dès que les lots sont dans l'atelier, pendant que les
  // miniatures se préparent ; l'avancement se retrouve en revenant sur l'écran.
  const jobs = useJobs((job) => {
    if (job.error) setError(job.error);
    if (job.result) setOpened({ ids: job.atelier_lots, result: job.result });
    refresh();
  }, kick);
  const running = jobs.find((j) => j.running);

  const analyze = async () => {
    setError(null);
    setOpened(null);
    setStarting(true);
    try {
      await atelier.analyze();
      setKick((k) => k + 1);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setStarting(false);
    }
  };

  return (
    <>
    <Steps current="lots" version={lots?.length ?? 0} />
    <main className="page at-page at-page-wide">
      <div className="page-head">
        <div>
          <div className="crumb">Atelier</div>
          <h1>Les lots</h1>
          <div className="sub">Choisissez le lot à traiter. Le travail est enregistré au fil de l'eau : on peut revenir ici et reprendre plus tard.</div>
        </div>
      </div>
      {error && <p className="error">{error}</p>}
      {planError && <p className="error">plan.json illisible, à corriger à la main : {planError}</p>}

      {server && <ServerPanel state={server} asking={asking} onProcess={() => void processNow()} />}
      <InboxPanel inbox={inbox} job={running} starting={starting} onAnalyze={analyze} />
      {opened && <OpenReport result={opened.result} onClose={() => setOpened(null)} />}

      <section className="at-section" aria-labelledby="lots-t">
        <div className="at-section-head">
          <h2 id="lots-t">Lots dans l'atelier</h2>
        </div>
        <PeopleJob />
        {note && <p className="at-meta" role="status">{note}</p>}
        {lots === null ? null : lots.length === 0 ? (
          <div className="at-empty">Aucun lot pour l'instant : analysez les photos arrivées dans la boîte d'arrivée.</div>
        ) : (
          lots.map((l) => (
            <LotRow key={l.id} lot={l} fresh={!!opened?.ids.includes(l.id)} job={running?.atelier_lots.includes(l.id) ? running : undefined} onChanged={refresh} onNote={setNote} />
          ))
        )}
      </section>

    </main>
    </>
  );
}

const files = (n: number) => `${fmt(n)} ${n > 1 ? "fichiers" : "fichier"}`;

/** « vers 03:22 », avec le jour si ce n'est pas aujourd'hui ; « d'un instant à l'autre » une fois l'heure passée. */
function transferTime(iso: string | null): string {
  const at = iso ? new Date(iso) : null;
  if (!at || at.getTime() <= Date.now()) return "d'un instant à l'autre";
  const time = at.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
  if (at.toDateString() === new Date().toDateString()) return `vers ${time}`;
  return `le ${at.toLocaleDateString("fr-FR", { weekday: "long", day: "numeric", month: "long" })} vers ${time}`;
}

const ORIGINS: Record<LotOrigin, { label: string; icon: ReactNode }> = {
  mobile: { label: "Mobile", icon: <><rect x="7" y="2.5" width="10" height="19" rx="2.5" /><path d="M11 18.5h2" /></> },
  inbox: { label: "Boîte d'arrivée", icon: <><path d="M3 13l3-8h12l3 8v6H3z" /><path d="M3 13h5l1.5 3h5L16 13h5" /></> },
};

/** D'où viennent les photos : pastille et nom dans un encart, en petit sur la ligne d'un lot. */
function Origin({ from, small }: { from: LotOrigin; small?: boolean }) {
  const size = small ? 14 : 24;
  return (
    <div className={`at-origin ${from}${small ? " small" : ""}`}>
      <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        {ORIGINS[from].icon}
      </svg>
      <span>{ORIGINS[from].label}</span>
    </div>
  );
}

/** GalWin relié à un serveur (homelab#514) : les photos des téléphones encore en route, étape par étape. Rien quand il
 * n'y a rien en attente. */
function ServerPanel({ state: s, asking, onProcess }: { state: ServerInbox; asking: boolean; onProcess: () => void }) {
  const lines: string[] = [];
  if (s.waiting > 0) {
    const next = s.transferring
      ? "transfert en cours"
      : s.backup
        ? "transfert après la sauvegarde en cours"
        : `transfert automatique ${transferTime(s.transfer_at)}`;
    lines.push(`${files(s.waiting)} ${s.waiting > 1 ? "reçus" : "reçu"} sur le serveur, ${next}`);
  }
  if (s.receiving > 0) lines.push(`Réception de ${files(s.receiving)} sur le serveur`);
  if (s.sending > 0) lines.push(`Réception de ${files(s.sending)} sur ce PC`);
  if (s.problem) lines.push(`${s.problem} Les photos des téléphones arriveront à son retour.`);
  if (s.unreadable > 0) lines.push(`${files(s.unreadable)} ${s.unreadable > 1 ? "illisibles ou incomplets, restés" : "illisible ou incomplet, resté"} sur le serveur`);
  if (lines.length === 0) return null;
  return (
    <section className="at-arrival" aria-label="Photos en attente sur le serveur">
      <div className="at-arrival-head">
        <Origin from="mobile" />
        <div className="at-grow" role="status">
          <h2>{lines[0]}</h2>
          {lines.slice(1).map((l) => <span key={l} className="at-meta">{l}</span>)}
        </div>
        {(s.problem || (s.waiting > 0 && !s.transferring && !s.backup)) && (
          <button className="btn primary" onClick={onProcess} disabled={asking || !!s.problem} title={s.problem || "Le serveur envoie tout de suite les photos reçues des téléphones, sans attendre l'heure prévue"}>
            Traiter maintenant
          </button>
        )}
      </div>
    </section>
  );
}

/** La boîte d'arrivée en clair (homelab#481) : ce qui attend, ce qui arrive encore, et l'analyse en cours. */
function InboxPanel({ inbox, job, starting, onAnalyze }: { inbox: InboxLot[] | null; job?: OpenJob; starting: boolean; onAnalyze: () => void }) {
  if (inbox === null) return null;
  const valid = inbox.filter((l) => !l.error);
  const count = valid.reduce((n, l) => n + l.photos, 0);
  const files = valid.reduce((n, l) => n + l.files, 0);
  const pending = inbox.reduce((n, l) => n + l.pending.length, 0);
  const unsupported = valid.reduce((n, l) => n + l.unsupported.length, 0);
  const subfolders = valid.flatMap((l) => l.subfolders);
  const title = job
    ? "Analyse en cours"
    : count > 0
      ? `${fmt(count)} ${count > 1 ? "nouvelles photos" : "nouvelle photo"} dans la boîte d'arrivée`
      : pending > 0
        ? "Des photos sont en cours de réception"
        : files > 0
          ? `${fmt(files)} fichier(s) dans la boîte d'arrivée, sans photo`
          : "Aucune nouvelle photo";
  return (
    <section className={`at-arrival${count > 0 || job ? " on" : ""}`} aria-label="Boîte d'arrivée">
      <div className="at-arrival-head">
        <Origin from="inbox" />
        <div className="at-grow">
          <h2 role="status">{title}</h2>
          <span className="at-meta">
            {!job && pending > 0 && `${fmt(pending)} fichier(s) en cours de réception, pris à la prochaine analyse. `}
            {!job && unsupported > 0 && `${fmt(unsupported)} fichier(s) non pris en charge. `}
            {!job && subfolders.length > 0 && `Sous-dossiers ignorés : ${subfolders.join(", ")}. `}
            <a href="#/compte">Recevoir les photos du téléphone</a>
          </span>
          {inbox.map((l) => l.error && <span key={l.id} className="error">{l.name} : {l.error}</span>)}
        </div>
        {!job && files > 0 && (
          <button className="btn primary" onClick={onAnalyze} disabled={starting}>
            Analyser
          </button>
        )}
      </div>
      {job && (
        <>
          <JobBar job={job} />
          <Filmstrip recent={job.recent} />
        </>
      )}
    </section>
  );
}

const FRAMES = 12;

/** Bande de vignettes qui défile pendant l'analyse : cases vides, puis les miniatures au fil de leur préparation. */
function Filmstrip({ recent }: { recent: OpenJob["recent"] }) {
  const frames = Array.from({ length: Math.max(FRAMES, recent.length) }, (_, i) => recent[i] ?? null);
  return (
    <div className="at-strip" aria-hidden="true">
      <div className="at-strip-track">
        {/* pas de chargement différé : les images entrent par le côté d'une bande qui défile */}
        {[...frames, ...frames].map((p, i) => (
          <div key={i} className="tile">{p && <img src={p.src ?? atelier.thumb(p.id, p.v!)} alt="" />}</div>
        ))}
      </div>
    </div>
  );
}

/** Compte rendu d'une ouverture : la répartition par mois de prise de vue (homelab#480), puis ce qui reste. */
function OpenReport({ result, onClose }: { result: OpenResult; onClose: () => void }) {
  const renamed = Object.entries(result.renamed);
  const one = result.lots.length === 1 ? result.lots[0] : null;
  return (
    <div className="at-report" role="status">
      <div className="at-grow">
        <strong>
          {one
            ? `${photos(one.photos)} ${one.merged ? `ajoutées au lot « ${one.lot} »` : `ouvertes dans « ${one.lot} »`}.`
            : `${photos(result.photos)} réparties sur ${fmt(result.lots.length)} mois :`}
        </strong>
        {!one && (
          <span>
            {result.lots
              .map((o) => `« ${o.lot} » : ${fmt(o.photos)} (${o.merged ? "ajoutées" : "nouveau lot"})`)
              .join(", ")}
            .
          </span>
        )}
        {renamed.length > 0 && <span>Renommés (nom déjà pris) : {renamed.map(([a, b]) => `${a} → ${b}`).join(", ")}.</span>}
        {result.pending.length > 0 && (
          <span>Laissés dans la boîte d'arrivée : {result.pending.map((p) => `${p.name} (${p.reason})`).join(", ")}.</span>
        )}
        {result.unsupported.length > 0 && <span>Non pris en charge, déplacés avec le lot : {result.unsupported.join(", ")}.</span>}
      </div>
      <button className="icon-btn" aria-label="Fermer" onClick={onClose}>
        ×
      </button>
    </div>
  );
}

function LotRow({ lot, fresh, job, onChanged, onNote }: { lot: LotSummary; fresh: boolean; job?: OpenJob; onChanged: () => void; onNote: (t: string | null) => void }) {
  const sortByDate = async () => {
    try {
      await atelier.sortLotByDate(lot.id);
      onNote(`« ${lot.name} » : photos remises dans l'ordre de prise de vue.`);
      onChanged();
    } catch (e) {
      onNote((e as Error).message);
    }
  };
  const [archiving, setArchiving] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [previewing, setPreviewing] = useState(false);
  const archive = async () => {
    setArchiving(true);
    try {
      const r = await atelier.archiveLot(lot.id);
      onNote(`« ${lot.name} » : ${photos(r.archived)} archivée${r.archived > 1 ? "s" : ""}.${r.warnings.length ? ` ${r.warnings.join(" ; ")}` : ""}`);
    } catch (e) {
      onNote((e as Error).message);
    } finally {
      setArchiving(false);
      setConfirming(false);
      onChanged();
    }
  };
  const done = lot.todo === 0;
  const pct = (n: number) => (lot.total ? (n / lot.total) * 100 : 0);
  const kept = lot.total - lot.discarded;
  return (
    <div className={`at-lot${fresh ? " fresh" : ""}`}>
      <button className="at-cover" aria-label={`Aperçu des photos de « ${lot.name} »`} title="Aperçu des photos" onClick={() => setPreviewing(true)}>
        {[0, 1, 2, 3].map((i) => (lot.cover[i] ? <Tile key={i} src={atelier.thumb(lot.cover[i].id, lot.cover[i].v)} /> : <div key={i} className="tile" />))}
      </button>
      <div className="at-grow">
        <div className="at-line">
          <span className="at-name">{lot.name}</span>
          {lot.origins.map((o) => <Origin key={o} from={o} small />)}
          <span className="at-meta">
            {photos(lot.total)}
            {lot.grouped > 0 && ` · ${fmt(lot.grouped)} dans un groupe`}
          </span>
          <button className="btn small" onClick={sortByDate} title="Remet les photos dans l'ordre de leur date de prise de vue (EXIF)">
            Ordre par date
          </button>
        </div>
        <div className="at-bar" role="img" aria-label={`${lot.checked} validées, ${lot.discarded} mises de côté, ${lot.todo} à retoucher`}>
          <div style={{ width: `${pct(lot.checked)}%` }} />
          <div className="discarded" style={{ width: `${pct(lot.discarded)}%` }} />
        </div>
        <span className="at-meta">
          {done ? `Les ${fmt(kept)} photos gardées sont validées` : `${fmt(lot.checked)} validées sur ${fmt(kept)}`}
          {lot.discarded > 0 && ` · ${fmt(lot.discarded)} mises de côté`}
          {lot.errors > 0 && <span className="error"> · {lot.errors} JSON illisible(s)</span>}
        </span>
        {job && <JobBar job={job} />}
      </div>
      <div className="at-row">
        <button className="btn" onClick={() => setPreviewing(true)}>Aperçu</button>
        {lot.checked === 0 && (
          <button className="btn" onClick={() => setConfirming(true)} disabled={archiving || !!job} title="Archiver tout le lot sans l'exporter">
            Archiver
          </button>
        )}
        {done ? (
          <>
            <a className="btn" href={href({ name: "atelier-lot", id: lot.id })} title="Trier et grouper : sens, ordre, groupes, mise de côté (Retoucher reste accessible ensuite)" onClick={() => rememberLot(lot.id)}>
              Revoir
            </a>
            <a className="btn primary" href={href({ name: "atelier-group" })} title="Groupes : compléter, fusionner, exporter" onClick={() => rememberLot(lot.id)}>
              Groupes
            </a>
          </>
        ) : (
          <a className="btn primary" href={href(resume(lot))} title={resumeTitle(lot)} onClick={() => rememberLot(lot.id)}>
            Traiter le lot
          </a>
        )}
      </div>
      {previewing && (
        <LotPreview
          lot={lot}
          onClose={() => setPreviewing(false)}
          action={
            <a className="btn primary" href={href(done ? { name: "atelier-lot", id: lot.id } : resume(lot))} onClick={() => rememberLot(lot.id)}>
              {done ? "Revoir le lot" : "Traiter le lot"}
            </a>
          }
        />
      )}
      {confirming && <ArchiveDialog lot={lot} busy={archiving} onClose={() => setConfirming(false)} onConfirm={archive} />}
    </div>
  );
}

/** Confirmation avant d'archiver un lot entier ; Annuler a le focus, Échap ou un clic à côté ferment. */
function ArchiveDialog({ lot, busy, onClose, onConfirm }: { lot: LotSummary; busy: boolean; onClose: () => void; onConfirm: () => void }) {
  const cancel = useRef<HTMLButtonElement>(null);
  const close = useRef(onClose);
  close.current = () => !busy && onClose();
  useEffect(() => {
    cancel.current?.focus();
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && close.current();
    addEventListener("keydown", onKey);
    return () => removeEventListener("keydown", onKey);
  }, []);
  return (
    <div className="dialog-backdrop" onMouseDown={(e) => e.target === e.currentTarget && close.current()}>
      <div className="dialog" role="dialog" aria-modal="true" aria-labelledby="archive-lot" aria-describedby="archive-lot-sub">
        <h2 id="archive-lot">Archiver ce lot ?</h2>
        <p className="dialog-sub" id="archive-lot-sub">
          « {lot.name} », {photos(lot.total)}. Les fichiers sont déplacés dans l'archive sans être exportés, et le lot disparaît de l'atelier.
          {lot.grouped > 0 && ` Photos retirées de leur groupe : ${fmt(lot.grouped)}.`}
        </p>
        <div className="dialog-actions">
          <button ref={cancel} className="btn" type="button" disabled={busy} onClick={onClose}>Annuler</button>
          <button className="btn primary" type="button" disabled={busy} onClick={onConfirm}>{busy ? "Archivage…" : "Archiver"}</button>
        </div>
      </div>
    </div>
  );
}

/** « Traiter le lot » (lot avec des photos à valider) reprend là où on s'est arrêté : rien de validé → Trier ; sinon →
 * Retoucher, au choix du groupe. Un lot entièrement validé affiche à la place « Revoir » (Trier) et « Groupes ». */
function resume(lot: LotSummary): Route {
  if (lot.todo > 0 && lot.checked === 0) return { name: "atelier-lot", id: lot.id };
  if (lot.todo > 0) return { name: "atelier-edit", id: lot.id };
  return { name: "atelier-group" };
}

function resumeTitle(lot: LotSummary): string {
  if (lot.todo > 0 && lot.checked === 0) return "Trier et grouper : sens, ordre, groupes, mise de côté";
  if (lot.todo > 0) return "Retoucher, groupe par groupe";
  return "Groupes : toutes les photos sont validées (Trier et Retoucher restent accessibles dans la barre des étapes)";
}
