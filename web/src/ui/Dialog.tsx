// Modal dialog on the native <dialog> (showModal: top layer, the page behind is inert). Focus goes in on open and back
// to the opener on close; Tab cycles inside; Esc, the close button and a click on the backdrop close it.
import { type KeyboardEvent, type ReactNode, type RefObject, useId, useLayoutEffect, useRef } from 'react';
import { focusables, trapTab } from './a11y';
import { Icon } from './icons';

interface DialogProps {
  title: string;
  onClose: () => void;
  children: ReactNode;
  testId: string;
  /** element that gets focus on open (default: the first focusable after the close button) */
  initialFocus?: RefObject<HTMLElement | null>;
  /** id of an element that describes the dialog (aria-describedby) */
  describedBy?: string;
  wide?: boolean;
  footer?: ReactNode;
}

export function Dialog({ title, onClose, children, testId, initialFocus, describedBy, wide, footer }: DialogProps) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const close = useRef(onClose);
  close.current = onClose;

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const back = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    if (!el.open) {
      if (typeof el.showModal === 'function') el.showModal();
      else el.setAttribute('open', '');
    }
    const first = initialFocus?.current ?? focusables(el).find((f) => !f.classList.contains('dialog-close')) ?? el;
    first.focus();
    return () => {
      if (el.open) el.close();
      if (back?.isConnected) back.focus();
    };
    // opened once per mount: the parent mounts the dialog to open it and unmounts it to close
  }, []);

  const onKeyDown = (e: KeyboardEvent<HTMLDialogElement>) => {
    if (e.key === 'Escape') {
      // our own close (not the native cancel), so the app's Esc handler does not also clear the selection
      e.preventDefault();
      e.stopPropagation();
      close.current();
      return;
    }
    trapTab(e, ref.current);
    // the workbench hotkeys (1-5, g/r/s, f, Delete) must not act behind a modal
    e.stopPropagation();
  };

  return (
    <dialog
      ref={ref}
      className={`dialog ${wide ? 'dialog-wide' : ''}`}
      aria-labelledby={titleId}
      aria-describedby={describedBy}
      aria-modal="true"
      data-testid={testId}
      onKeyDown={onKeyDown}
      onCancel={(e) => {
        e.preventDefault();
        close.current();
      }}
      onClick={(e) => {
        if (e.target === ref.current) close.current(); // the backdrop (the dialog box itself has no padding)
      }}
    >
      <div className="dialog-frame">
        <header className="dialog-head">
          <h2 id={titleId} className="dialog-title">
            {title}
          </h2>
          <button type="button" className="dialog-close" aria-label={`Close ${title}`} onClick={() => close.current()} data-testid={`${testId}-close`}>
            <Icon name="close" size={14} />
          </button>
        </header>
        <div className="dialog-body">{children}</div>
        {footer && <footer className="dialog-foot">{footer}</footer>}
      </div>
    </dialog>
  );
}
