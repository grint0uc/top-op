// UI-only state (theme, ribbon tab, which property page is open, viewport display options). Nothing here is part
// of the project document or reaches the server; the theme preference is a per-browser convenience.
import { create } from 'zustand';
import { type ActiveItem, useStore } from '../state/store';

export type ThemePref = 'system' | 'light' | 'dark';
export type RibbonTab = 'model' | 'bc' | 'domain' | 'optimize' | 'results';
/** Feature-tree groups; each opens one property page. An active item (load/support/ref/design) shows its own page. */
export type PageId = 'part' | 'refs' | 'loads' | 'supports' | 'domain' | 'study' | 'material' | 'results';
export type DisplayStyle = 'shaded' | 'edges' | 'wireframe';
export type Axis = 'x' | 'y' | 'z';

export interface SectionState {
  on: boolean;
  axis: Axis;
  /** plane position as a fraction of the content box along `axis` */
  t: number;
}

/** Modal dialogs over the workbench (one at a time). */
export type DialogId = 'welcome' | 'about' | 'shortcuts';
/** Unit system the fields are labelled in. Labels only: top-op never converts (the solver is unit-free). */
export type UnitSystem = 'mm-N-MPa' | 'm-N-Pa' | 'in-lbf-psi';

export interface ContextMenuState {
  x: number;
  y: number;
  items: { label: string; testId?: string; danger?: boolean; disabled?: boolean; run: () => void }[];
  /** where focus goes back when the menu closes (the row or button that opened it) */
  returnFocus?: HTMLElement | null;
}

interface UiState {
  themePref: ThemePref;
  dark: boolean;
  tab: RibbonTab;
  page: PageId;
  display: DisplayStyle;
  section: SectionState;
  /** tree groups the user folded */
  folded: Partial<Record<PageId, boolean>>;
  /** item id being renamed inline in the tree */
  renaming: string | null;
  menu: ContextMenuState | null;
  /** single-character hotkeys (1-5, g/r/s, f); WCAG 2.1.4 wants a way to turn them off */
  shortcuts: boolean;
  setShortcuts: (on: boolean) => void;
  dialog: DialogId | null;
  /** Opening / closing the welcome dialog also remembers that it was seen (it opens by itself on the first run only). */
  setDialog: (d: DialogId | null) => void;
  units: UnitSystem;
  setUnits: (u: UnitSystem) => void;
  /** material preset last picked (S235 and S355 share E and nu, so the match alone cannot tell them apart) */
  materialPreset: string | null;
  setMaterialPreset: (id: string | null) => void;
  setThemePref: (t: ThemePref) => void;
  setTab: (t: RibbonTab) => void;
  /** Open a property page: clears the active item (its page would win otherwise) and follows with the ribbon tab. */
  openPage: (p: PageId) => void;
  setDisplay: (d: DisplayStyle) => void;
  setSection: (patch: Partial<SectionState>) => void;
  toggleFold: (p: PageId) => void;
  setRenaming: (id: string | null) => void;
  setMenu: (m: ContextMenuState | null) => void;
}

const THEME_KEY = 'topop.ui.theme';
const SHORTCUTS_KEY = 'topop.ui.shortcuts';
export const WELCOME_KEY = 'topop.welcome.v1';
const UNITS_KEY = 'topop.ui.units';

function readWelcomeSeen(): boolean {
  try {
    return localStorage.getItem(WELCOME_KEY) !== null;
  } catch {
    return false;
  }
}

function readUnits(): UnitSystem {
  try {
    const v = localStorage.getItem(UNITS_KEY);
    return v === 'm-N-Pa' || v === 'in-lbf-psi' ? v : 'mm-N-MPa';
  } catch {
    return 'mm-N-MPa';
  }
}

function readShortcuts(): boolean {
  try {
    return localStorage.getItem(SHORTCUTS_KEY) !== 'off';
  } catch {
    return true;
  }
}

function readThemePref(): ThemePref {
  try {
    const v = localStorage.getItem(THEME_KEY);
    return v === 'light' || v === 'dark' ? v : 'system';
  } catch {
    return 'system';
  }
}

const media = typeof window !== 'undefined' && window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
const resolveDark = (pref: ThemePref): boolean => (pref === 'system' ? !!media?.matches : pref === 'dark');

export const PAGE_TAB: Record<PageId, RibbonTab> = {
  part: 'model',
  refs: 'domain',
  loads: 'bc',
  supports: 'bc',
  domain: 'domain',
  study: 'optimize',
  material: 'optimize',
  results: 'results',
};

export const TAB_PAGE: Record<RibbonTab, PageId> = {
  model: 'part',
  bc: 'loads',
  domain: 'domain',
  optimize: 'study',
  results: 'results',
};

export const itemPage = (a: NonNullable<ActiveItem>): PageId =>
  a.kind === 'load' ? 'loads' : a.kind === 'support' ? 'supports' : a.kind === 'ref' ? 'refs' : 'part';

const initialPref = readThemePref();

export const useUi = create<UiState>()((set) => ({
  themePref: initialPref,
  dark: resolveDark(initialPref),
  tab: 'model',
  page: 'part',
  display: 'edges',
  section: { on: false, axis: 'x', t: 0.5 },
  folded: {},
  renaming: null,
  menu: null,
  shortcuts: readShortcuts(),
  dialog: readWelcomeSeen() ? null : 'welcome',
  setDialog: (dialog) => {
    if (dialog === 'welcome' || useUi.getState().dialog === 'welcome') {
      try {
        localStorage.setItem(WELCOME_KEY, 'seen');
      } catch {
        // storage blocked: the welcome dialog shows again on the next start
      }
    }
    set({ dialog });
  },
  units: readUnits(),
  materialPreset: null,
  setMaterialPreset: (materialPreset) => set({ materialPreset }),
  setUnits: (units) => {
    try {
      localStorage.setItem(UNITS_KEY, units);
    } catch {
      // storage blocked: the choice lasts for this page only
    }
    set({ units });
  },
  setShortcuts: (shortcuts) => {
    try {
      if (shortcuts) localStorage.removeItem(SHORTCUTS_KEY);
      else localStorage.setItem(SHORTCUTS_KEY, 'off');
    } catch {
      // storage blocked: the choice lasts for this page only
    }
    set({ shortcuts });
  },
  setThemePref: (themePref) => {
    try {
      if (themePref === 'system') localStorage.removeItem(THEME_KEY);
      else localStorage.setItem(THEME_KEY, themePref);
    } catch {
      // storage blocked: the choice lasts for this page only
    }
    set({ themePref, dark: resolveDark(themePref) });
  },
  setTab: (tab) => set({ tab }),
  openPage: (page) => {
    if (useStore.getState().activeItem) useStore.getState().setActiveItem(null);
    set({ page, tab: PAGE_TAB[page] });
  },
  setDisplay: (display) => set({ display }),
  setSection: (patch) => set((s) => ({ section: { ...s.section, ...patch } })),
  toggleFold: (p) => set((s) => ({ folded: { ...s.folded, [p]: !s.folded[p] } })),
  setRenaming: (renaming) => set({ renaming }),
  setMenu: (menu) => set({ menu }),
}));

media?.addEventListener?.('change', () => {
  const s = useUi.getState();
  if (s.themePref === 'system') useUi.setState({ dark: media.matches });
});

// An item that becomes active (added, clicked in the tree, picked for the gizmo) opens its page and the ribbon tab of
// its stage; when it is released (Esc, deleted) the page of its group stays, so the user lands on the list it belonged to.
useStore.subscribe((s, prev) => {
  if (s.activeItem && s.activeItem !== prev.activeItem) {
    const page = itemPage(s.activeItem);
    const ui = useUi.getState();
    if (ui.page !== page || ui.tab !== PAGE_TAB[page]) useUi.setState({ page, tab: PAGE_TAB[page] });
  }
});

/** Applies the resolved theme to <html data-theme>, so the CSS tokens switch. */
export function installTheme(): void {
  const apply = (dark: boolean) => {
    document.documentElement.dataset.theme = dark ? 'dark' : 'light';
  };
  apply(useUi.getState().dark);
  useUi.subscribe((s, p) => {
    if (s.dark !== p.dark) apply(s.dark);
  });
}
