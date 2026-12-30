/** Icônes du menu, au trait, à la couleur du texte. */
const PATHS = {
  explorer: <><rect x="3" y="4" width="7" height="7" rx="1.5" /><rect x="14" y="4" width="7" height="7" rx="1.5" /><rect x="3" y="14" width="7" height="7" rx="1.5" /><rect x="14" y="14" width="7" height="7" rx="1.5" /></>,
  timeline: <path d="M4 12h16M7 8v8M12 5v14M17 9v6" />,
  folders: <path d="M3 6.5A1.5 1.5 0 014.5 5H9l2 2.5h8.5A1.5 1.5 0 0121 9v9a1.5 1.5 0 01-1.5 1.5h-15A1.5 1.5 0 013 18z" />,
  map: <><path d="M12 21s6.5-6.2 6.5-11a6.5 6.5 0 00-13 0c0 4.8 6.5 11 6.5 11z" /><circle cx="12" cy="10" r="2.3" /></>,
  people: <><circle cx="9" cy="8" r="3.5" /><path d="M2.5 20a6.5 6.5 0 0113 0M16 5a3.5 3.5 0 010 6.5M18 14.5a6.5 6.5 0 013.5 5.5" /></>,
  atelier: <path d="M6 2v16h16M2 6h16v16" />,
  undated: <><rect x="3" y="5" width="18" height="16" rx="2" /><path d="M3 10h18M8 2.5v5M16 2.5v5" /></>,
  duplicates: <><rect x="3" y="3" width="13" height="13" rx="2" /><path d="M8 20.5h10.5a2 2 0 002-2V8" /></>,
  trash: <path d="M4 7h16M9 7V4h6v3M6 7l1 14h10l1-14" />,
  history: <path d="M3.5 12a8.5 8.5 0 108.5-8.5A8.5 8.5 0 005 7.2M4 3v5h5M12 7.5V12l3 2" />,
  shares: <><circle cx="6" cy="12" r="2.5" /><circle cx="18" cy="5.5" r="2.5" /><circle cx="18" cy="18.5" r="2.5" /><path d="M8.3 10.9l7.4-4.2M8.3 13.1l7.4 4.2" /></>,
  received: <path d="M3 13l3-8h12l3 8v6H3zM3 13h5l1.5 3h5L16 13h5" />,
  publish: <path d="M12 20V5M5.5 11.5L12 5l6.5 6.5" />,
  done: <path d="M5 12.5l4.5 4.5L19 7.5" />,
  index: <path d="M20 11a8 8 0 00-14-4.5L3.5 9M3.5 4v5h5M4 13a8 8 0 0014 4.5l2.5-2.5M20.5 20v-5h-5" />,
  settings: <><path d="M4 7h9M17 7h3M4 17h3M11 17h9" /><circle cx="15" cy="7" r="2" /><circle cx="9" cy="17" r="2" /></>,
  panel: <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M9.5 4v16" /></>,
  photo: <><rect x="3" y="4" width="18" height="16" rx="2" /><circle cx="8.5" cy="9.5" r="1.7" /><path d="M4 18l5.5-5 3.5 3 3-2.5 4.5 4" /></>,
  video: <><rect x="3" y="5" width="18" height="14" rx="2" /><path d="M10 9v6l5-3z" /></>,
  alert: <><path d="M12 4L2.8 19.5h18.4z" /><path d="M12 10v4.5M12 17v.1" /></>,
  menu: <path d="M4 6h16M4 12h16M4 18h16" />,
  edit: <path d="M4 20l1-4.5L16.5 4a2 2 0 013 0l.5.5a2 2 0 010 3L8.5 19 4 20zM14.5 6l3.5 3.5" />,
  move: <path d="M4 8h15M15 4l4 4-4 4M20 16H5M9 12l-4 4 4 4" />,
  flip: <path d="M7 4v16M3.5 16.5L7 20l3.5-3.5M17 20V4M13.5 7.5L17 4l3.5 3.5" />,
  fold: <path d="M14.5 5.5L8 12l6.5 6.5" />,
};
export type IconName = keyof typeof PATHS;

export function Icon({ name, size = 18 }: { name: IconName; size?: number }) {
  return (
    <svg className="icon" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {PATHS[name]}
    </svg>
  );
}

export function Logo() {
  return (
    <svg className="icon" width="22" height="22" viewBox="0 0 24 24" aria-hidden="true">
      <circle cx="12" cy="12" r="9" fill="none" stroke="var(--accent)" strokeWidth="1.6" />
      <circle cx="12" cy="12" r="3" fill="var(--accent)" />
    </svg>
  );
}
