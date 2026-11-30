// Help menu (title bar), the first-run welcome dialog with the built-in samples, About (version, licence key,
// diagnostics), the keyboard shortcut sheet, and the licence badge of the status bar. Licences are soft: nothing here
// ever blocks a feature; an unlicensed copy only says that it is the non-commercial edition.
import { type KeyboardEvent, useEffect, useId, useRef, useState } from 'react';
import { api } from '../api/client';
import { openSample } from '../state/actions';
import {
  COMMERCIAL_ISSUE_URL,
  COMMERCIAL_URL,
  LICENSE_URL,
  PRICING_URL,
  REPO_URL,
  USER_GUIDE_URL,
  activateLicense,
  activationError,
  licenseLabel,
  licenseMeaning,
  loadAbout,
  loadExamples,
  removeLicense,
  useMeta,
} from '../state/meta';
import { useStore } from '../state/store';
import { menuKeys, trapTab } from './a11y';
import { Banner, Details } from './controls';
import { Dialog } from './Dialog';
import { AppMark, Icon } from './icons';
import { pickFile } from './ImportPanel';
import { type DialogId, useUi } from './uiStore';

const ext = { target: '_blank', rel: 'noopener noreferrer' } as const;

/** Closes the open modal at once (the hidden file inputs are inert while it is open), then runs `fn`. */
function afterClose(fn: () => void): void {
  document.querySelectorAll<HTMLDialogElement>('dialog[open]').forEach((d) => d.close());
  useUi.getState().setDialog(null);
  fn();
}

/** Opens a sample; on success the Study page shows, so Run is one click away. */
export async function openSampleAndShow(id: string, title?: string): Promise<void> {
  if (await openSample(id, title)) useUi.getState().openPage('study');
}

/** The built-in sample projects as buttons (welcome dialog and the viewport's start card). */
export function SampleList({ testPrefix, onOpen, compact }: { testPrefix: string; onOpen?: () => void; compact?: boolean }) {
  const examples = useMeta((s) => s.examples);
  const error = useMeta((s) => s.examplesError);
  const busy = useStore((s) => s.busy);
  useEffect(() => {
    void loadExamples();
  }, []);
  if (error) return <p className="dim">Samples are not available from this engine ({error}).</p>;
  if (!examples) return <p className="dim">Loading samples...</p>;
  return (
    <ul className={`samples ${compact ? 'compact' : ''}`} data-testid={`${testPrefix}-samples`}>
      {examples.map((x) => (
        <li key={x.id}>
          <button
            type="button"
            className="sample"
            disabled={busy === 'Open sample'}
            data-testid={`${testPrefix}-sample-${x.id}`}
            onClick={() => {
              onOpen?.();
              void openSampleAndShow(x.id, x.title);
            }}
          >
            <span className="sample-title">{x.title}</span>
            {!compact && <span className="sample-desc">{x.description}</span>}
            {!compact && (
              <span className="sample-meta">
                {x.n_loads} force{x.n_loads === 1 ? '' : 's'} · {x.n_supports} fixture{x.n_supports === 1 ? '' : 's'}
                {x.n_ref_models > 0 ? ` · ${x.n_ref_models} keep-out` : ''} · ready to run
              </span>
            )}
          </button>
        </li>
      ))}
    </ul>
  );
}

function WelcomeDialog({ onClose }: { onClose: () => void }) {
  const descId = useId();
  return (
    <Dialog
      title="Welcome to top-op"
      testId="welcome-dialog"
      onClose={onClose}
      describedBy={descId}
      wide
      footer={
        <>
          <span className="dim grow">Reopen this window any time from Help &gt; Welcome and samples.</span>
          <button type="button" className="btn primary" onClick={onClose} data-testid="welcome-start">
            Start
          </button>
        </>
      }
    >
      <div className="welcome-hero">
        <AppMark size={32} />
        <p id={descId}>
          top-op finds the lightest shape that still carries your loads: import a part, mark where it is held and where it is
          pushed, and it carves away the material that does no work.
        </p>
      </div>
      <h3 className="dialog-sub">Open a sample (one click, ready to run)</h3>
      <SampleList testPrefix="welcome-dialog" onOpen={() => afterClose(() => undefined)} />
      <h3 className="dialog-sub">Or start with your own part</h3>
      <div className="row wrap">
        <button type="button" className="btn primary" data-testid="welcome-dialog-import" onClick={() => afterClose(() => pickFile('mesh'))}>
          <Icon name="import" size={14} />
          Import your own model
        </button>
        <button type="button" className="btn" data-testid="welcome-dialog-open" onClick={() => afterClose(() => pickFile('project'))}>
          <Icon name="open" size={14} />
          Open a saved project
        </button>
        <a className="btn ghost" href={USER_GUIDE_URL} {...ext} data-testid="welcome-guide">
          <Icon name="help" size={14} />
          Read the user guide
        </a>
      </div>
      <p className="dim">STL, STEP, 3MF, OBJ and PLY files work. Your models stay on this computer.</p>
    </Dialog>
  );
}

function LicenseSection() {
  const about = useMeta((s) => s.about);
  const lic = about?.license ?? null;
  const [key, setKey] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<{ text: string; details: string | null } | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const keyId = useId();

  const activate = async () => {
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      const st = await activateLicense(key);
      setKey('');
      setDone(st.status === 'valid' ? 'Licence key saved. Thank you!' : 'Licence key saved, but it does not cover this use: see the status above.');
    } catch (e) {
      setError(activationError(e));
    } finally {
      setBusy(false);
    }
  };
  const remove = async () => {
    setBusy(true);
    setError(null);
    setDone(null);
    try {
      await removeLicense();
      setDone('Licence key removed from this computer.');
    } catch (e) {
      setError(activationError(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="about-section" aria-labelledby={`${keyId}-h`}>
      <h3 className="dialog-sub" id={`${keyId}-h`}>
        Licence
      </h3>
      <div className={`lic-state lic-${lic?.status ?? 'unknown'}`} data-testid="about-license" data-status={lic?.status ?? 'unknown'}>
        <b data-testid="about-license-label">{lic ? licenseLabel(lic) : 'Licence status unknown'}</b>
        <span>{licenseMeaning(lic)}</span>
        {lic && lic.status !== 'noncommercial' && (
          <span className="dim" data-testid="about-license-message">
            {lic.message}
          </span>
        )}
        {lic?.source === 'env' && <span className="dim">The key comes from the TOPOP_LICENSE_KEY environment variable, which takes precedence.</span>}
      </div>
      <label className="field" htmlFor={keyId}>
        <span className="field-label">{lic && lic.status !== 'noncommercial' ? 'Replace the licence key' : 'Enter a licence key'}</span>
      </label>
      <textarea
        id={keyId}
        className="text key-input"
        rows={3}
        spellCheck={false}
        autoComplete="off"
        placeholder="TOPOP1...."
        value={key}
        onChange={(e) => setKey(e.target.value)}
        data-testid="license-key"
      />
      <div className="row wrap">
        <button type="button" className="btn primary" disabled={busy || key.trim() === ''} onClick={() => void activate()} data-testid="license-activate">
          <Icon name="key" size={14} />
          Activate
        </button>
        {lic?.source === 'file' && (
          <button type="button" className="btn" disabled={busy} onClick={() => void remove()} data-testid="license-remove">
            Remove licence key
          </button>
        )}
      </div>
      <div aria-live="polite" className="stack">
        {error && (
          <Banner kind="error" testId="license-error" live={false}>
            <div className="stack grow">
              <span>{error.text}</span>
              <Details text={error.details} testId="license-error-details" />
            </div>
          </Banner>
        )}
        {done && (
          <p className="ok-text" data-testid="license-done">
            {done}
          </p>
        )}
      </div>
      <p className="dim">
        Licence keys are checked on this computer only (no activation server, nothing is sent anywhere). Without a key every
        feature still works.
      </p>
      <ul className="link-list">
        <li>
          <a href={PRICING_URL} {...ext} data-testid="about-pricing">
            Plans and pricing (Indie, Pro, Enterprise)
          </a>
        </li>
        <li>
          <a href={COMMERCIAL_URL} {...ext} data-testid="about-commercial">
            Commercial licence terms
          </a>
        </li>
        <li>
          <a href={LICENSE_URL} {...ext}>
            Free licence: PolyForm Noncommercial 1.0.0
          </a>
        </li>
        <li data-testid="about-third-party">
          The desktop download carries LICENSE, COMMERCIAL-LICENSE.md and THIRD_PARTY_LICENSES.txt (the licences of the
          bundled open-source libraries) next to the app.
        </li>
        <li>
          To buy or ask: <a href={COMMERCIAL_ISSUE_URL} {...ext}>open a GitHub issue titled “Commercial license”</a> or contact
          @grint0uc.
        </li>
      </ul>
    </section>
  );
}

function DiagnosticsSection() {
  const [state, setState] = useState<{ kind: 'idle' | 'busy' | 'copied' | 'manual' | 'error'; text?: string }>({ kind: 'idle' });
  const box = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    if (state.kind === 'manual') box.current?.select();
  }, [state.kind]);
  const copy = async () => {
    setState({ kind: 'busy' });
    let text: string;
    try {
      text = JSON.stringify(await api.diagnostics(), null, 2);
    } catch (e) {
      setState({ kind: 'error', text: e instanceof Error ? e.message : String(e) });
      return;
    }
    try {
      if (!navigator.clipboard?.writeText) throw new Error('no clipboard');
      await navigator.clipboard.writeText(text);
      setState({ kind: 'copied', text });
    } catch {
      setState({ kind: 'manual', text }); // clipboard blocked (permissions, insecure context): select-and-copy by hand
    }
  };
  return (
    <section className="about-section">
      <h3 className="dialog-sub">Support</h3>
      <p className="dim">
        Diagnostics lists the versions, operating system, threads and licence plan and status (never the key, the licensee
        name or the licence id; your home folder is shown as ~). Paste it into a bug report.
      </p>
      <div className="row wrap">
        <button type="button" className="btn" disabled={state.kind === 'busy'} onClick={() => void copy()} data-testid="copy-diagnostics">
          Copy diagnostics
        </button>
        <a className="btn ghost" href={`${REPO_URL}/issues/new`} {...ext}>
          Report a problem
        </a>
      </div>
      <div aria-live="polite">
        {state.kind === 'copied' && (
          <p className="ok-text" data-testid="diagnostics-status">
            Diagnostics copied to the clipboard.
          </p>
        )}
        {state.kind === 'error' && (
          <p className="red" data-testid="diagnostics-status">
            Could not read the diagnostics: {state.text}
          </p>
        )}
        {state.kind === 'manual' && (
          <p data-testid="diagnostics-status">The clipboard is not available here: copy the text below (it is selected).</p>
        )}
      </div>
      {state.kind === 'manual' && (
        <textarea ref={box} className="text diag-text" readOnly rows={8} value={state.text} aria-label="Diagnostics" data-testid="diagnostics-text" />
      )}
    </section>
  );
}

function AboutDialog({ onClose }: { onClose: () => void }) {
  const about = useMeta((s) => s.about);
  const aboutError = useMeta((s) => s.aboutError);
  useEffect(() => {
    void loadAbout();
  }, []);
  const update = about?.update;
  return (
    <Dialog title="About top-op" testId="about-dialog" onClose={onClose} wide>
      <div className="welcome-hero">
        <AppMark size={32} />
        <div className="stack">
          <span>
            <b>top-op</b> topology optimization for your own parts
          </span>
          <dl className="kv">
            <dt>Version</dt>
            <dd data-testid="about-version">{about?.version ?? '...'}</dd>
            <dt>Released</dt>
            <dd data-testid="about-release">{about?.release_date ?? '...'}</dd>
          </dl>
        </div>
      </div>
      {aboutError && !about && <Banner kind="warn">The engine did not answer: {aboutError}</Banner>}
      {update?.available && (
        <Banner kind="info" testId="about-update">
          <Icon name="info" size={14} className="banner-icon" />
          <span className="grow">
            Update available: v{update.latest}.{' '}
            <a href={update.url} {...ext}>
              Download it
            </a>
          </span>
        </Banner>
      )}
      <LicenseSection />
      <DiagnosticsSection />
      <section className="about-section">
        <h3 className="dialog-sub">Privacy</h3>
        <p className="dim" data-testid="about-privacy">
          Your models never leave this computer: top-op has no telemetry and no account. The desktop app only asks GitHub
          whether a newer release exists.
        </p>
        <p className="dim">
          Built on open-source components (NumPy, SciPy, trimesh, scikit-image, FastAPI, three.js, React and others) under
          their own licences; see the <a href={REPO_URL} {...ext}>repository</a>. Results are engineering suggestions, not a
          certified analysis: check every part before it carries a load.
        </p>
      </section>
    </Dialog>
  );
}

const SHORTCUTS: [string, string][] = [
  ['1 / 2 / 3 / 4 / 5', 'Rotate view / Pick faces / Paint faces / Gizmo / Query'],
  ['G / R / S', 'Gizmo: move / rotate / scale'],
  ['F', 'Fit all'],
  ['Shift + click', 'Grow the picked face over the flat region'],
  ['Ctrl / Cmd + click', 'Remove a face from the selection'],
  ['Esc', 'Clear the selection, release the active item, close a menu or dialog'],
  ['Delete / Backspace', 'Delete the active force, fixture or reference body'],
  ['Arrow keys', 'Move in the feature tree, ribbon tabs and menus'],
];

function ShortcutsDialog({ onClose }: { onClose: () => void }) {
  return (
    <Dialog title="Keyboard shortcuts" testId="shortcuts-dialog" onClose={onClose}>
      <table className="shortcut-table">
        <thead>
          <tr>
            <th scope="col">Keys</th>
            <th scope="col">Action</th>
          </tr>
        </thead>
        <tbody>
          {SHORTCUTS.map(([k, v]) => (
            <tr key={k}>
              <td>
                <kbd>{k}</kbd>
              </td>
              <td>{v}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="dim">The single-key shortcuts can be turned off with the keyboard button in the title bar.</p>
    </Dialog>
  );
}

/** Whichever dialog the UI store says is open. */
export function Dialogs() {
  const dialog = useUi((s) => s.dialog);
  const close = () => useUi.getState().setDialog(null);
  if (dialog === 'welcome') return <WelcomeDialog onClose={close} />;
  if (dialog === 'about') return <AboutDialog onClose={close} />;
  if (dialog === 'shortcuts') return <ShortcutsDialog onClose={close} />;
  return null;
}

/** Title-bar Help menu: welcome and samples, user guide, shortcuts, about / licence. */
export function HelpMenu() {
  const [open, setOpen] = useState(false);
  const btn = useRef<HTMLButtonElement>(null);
  const pop = useRef<HTMLDivElement>(null);
  const menuId = useId();
  useEffect(() => {
    if (!open) return;
    pop.current?.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
    const close = (e: PointerEvent) => {
      if (!(e.target instanceof Element) || !e.target.closest('.help-wrap')) setOpen(false);
    };
    window.addEventListener('pointerdown', close);
    return () => window.removeEventListener('pointerdown', close);
  }, [open]);
  const show = (d: DialogId) => {
    setOpen(false);
    btn.current?.focus(); // the dialog returns focus to whatever had it when it opened: the Help button, not <body>
    useUi.getState().setDialog(d);
  };
  const keys = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      setOpen(false);
      btn.current?.focus();
      return;
    }
    if (menuKeys(e, pop.current) || trapTab(e, pop.current)) e.stopPropagation();
  };
  const item = (label: string, testId: string, run: () => void) => (
    <button type="button" role="menuitem" tabIndex={-1} className="ctx-item" data-testid={testId} onClick={run}>
      {label}
    </button>
  );
  return (
    <div className="help-wrap">
      <button
        ref={btn}
        type="button"
        className="qat-btn"
        aria-label="Help"
        title="Help: samples, user guide, shortcuts, about and licence"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        onClick={() => setOpen(!open)}
        onKeyDown={(e) => {
          if (e.key === 'ArrowDown' && !open) {
            e.preventDefault();
            setOpen(true);
          }
        }}
        data-testid="help-menu"
      >
        <Icon name="help" size={16} />
      </button>
      {open && (
        <div className="ctx-menu help-menu" role="menu" aria-label="Help" id={menuId} ref={pop} onKeyDown={keys} data-testid="help-menu-list">
          {item('Welcome and samples', 'help-welcome', () => show('welcome'))}
          <a role="menuitem" tabIndex={-1} className="ctx-item" href={USER_GUIDE_URL} {...ext} data-testid="help-guide" onClick={() => setOpen(false)}>
            User guide <Icon name="link" size={11} />
          </a>
          {item('Keyboard shortcuts', 'help-shortcuts', () => show('shortcuts'))}
          {item('About top-op and licence', 'help-about', () => show('about'))}
        </div>
      )}
    </div>
  );
}

/** Status-bar licence badge. Non-commercial links to the plans; anything else opens About, where the key is managed. */
export function LicenseBadge() {
  const about = useMeta((s) => s.about);
  if (!about) return null;
  const lic = about.license;
  const tip = lic.status === 'noncommercial' ? licenseMeaning(lic) : `${licenseMeaning(lic)} ${lic.message}`;
  if (lic.status === 'noncommercial')
    return (
      <a className="sb-item lic-badge lic-noncommercial" href={PRICING_URL} {...ext} title={tip} data-testid="license-badge" data-status={lic.status}>
        Non-commercial use
      </a>
    );
  return (
    <button
      type="button"
      className={`sb-item lic-badge lic-${lic.status}`}
      title={tip}
      aria-label={`${licenseLabel(lic)}. ${tip} Open About to manage the licence key.`}
      onClick={() => useUi.getState().setDialog('about')}
      data-testid="license-badge"
      data-status={lic.status}
    >
      {lic.status !== 'valid' && <Icon name="warn" size={11} />}
      {licenseLabel(lic)}
    </button>
  );
}
