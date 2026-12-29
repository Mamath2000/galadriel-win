import { useEffect, useRef, type ReactNode } from "react";
import { createRoot } from "react-dom/client";

export interface Question {
  title: string; // la question
  text?: ReactNode; // ce qui va se passer
  action: string; // ce que fait le bouton, jamais « OK »
  cancel?: string;
  danger?: boolean; // quelque chose est perdu, supprimé ou réécrit
}

let asking = false;

/** Demande une confirmation : vrai si l'on confirme. Remplace `confirm()` du navigateur, à ne jamais utiliser (ni `alert()`
 * ni `prompt()`). Le reste de la page est inerte tant que la fenêtre est ouverte, raccourcis clavier compris. Une seule
 * question à la fois : la suivante est refusée. */
export function askConfirm(question: Question): Promise<boolean> {
  if (asking) return Promise.resolve(false);
  asking = true;
  return new Promise((resolve) => {
    // Après l'événement en cours : le même appui sur Échap qui pose la question la fermerait aussitôt.
    window.setTimeout(() => {
      const host = document.body.appendChild(document.createElement("div"));
      const root = createRoot(host);
      const answer = (yes: boolean) => {
        if (!asking) return;
        asking = false;
        root.unmount();
        host.remove();
        resolve(yes);
      };
      root.render(<Ask {...question} onAnswer={answer} />);
    });
  });
}

/** `<dialog>` modal : au-dessus de tout, focus gardé dedans puis rendu au bouton d'origine. « Annuler » a le focus ; Échap,
 * un clic à côté ou un changement de page annulent. */
function Ask({ title, text, action, cancel = "Annuler", danger, onAnswer }: Question & { onAnswer: (yes: boolean) => void }) {
  const box = useRef<HTMLDialogElement>(null);
  const stay = useRef<HTMLButtonElement>(null);
  const reply = (yes: boolean) => {
    box.current?.close(); // rend le focus
    onAnswer(yes);
  };
  const no = useRef(() => reply(false));
  useEffect(() => {
    box.current?.showModal();
    stay.current?.focus();
    const leave = () => no.current();
    addEventListener("hashchange", leave);
    addEventListener("popstate", leave);
    return () => {
      removeEventListener("hashchange", leave);
      removeEventListener("popstate", leave);
    };
  }, []);
  return (
    <dialog
      ref={box}
      className="dialog ask"
      role="alertdialog"
      tabIndex={-1}
      aria-labelledby="ask-title"
      aria-describedby={text ? "ask-text" : undefined}
      onCancel={(e) => {
        e.preventDefault();
        reply(false);
      }}
      onKeyDown={(e) => {
        e.stopPropagation(); // les raccourcis de l'écran dessous restent inactifs
        if (e.repeat && e.key !== "Tab") e.preventDefault(); // touche restée enfoncée : ne répond pas à la question
        else if (e.key === "Escape") {
          e.preventDefault();
          reply(false);
        }
      }}
      onMouseDown={(e) => {
        const r = e.currentTarget.getBoundingClientRect();
        if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) reply(false);
      }}
    >
      <div className="ask-body">
        <span className={`ask-icon${danger ? " danger" : ""}`} aria-hidden="true">
          <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            {danger ? <path d="M12 4L2.8 20h18.4zM12 10v4.5M12 17.4v.1" /> : <path d="M5 12.5l4.5 4.5L19 7.5" />}
          </svg>
        </span>
        <div>
          <h2 id="ask-title">{title}</h2>
          {text && <p className="dialog-sub" id="ask-text">{text}</p>}
        </div>
      </div>
      <div className="dialog-actions">
        <button ref={stay} type="button" className="btn" onClick={() => reply(false)}>{cancel}</button>
        <button type="button" className={`btn ${danger ? "danger" : "primary"}`} onClick={() => reply(true)}>{action}</button>
      </div>
    </dialog>
  );
}
