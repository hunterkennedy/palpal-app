'use client';

import { useId } from 'react';
import ReactDOM from 'react-dom';
import { X } from 'lucide-react';
import { useFocusTrap } from '@/hooks/useFocusTrap';

interface KeyboardShortcutsDialogProps {
  open: boolean;
  onClose: () => void;
}

const SHORTCUTS = [
  { keys: '/', label: 'Focus the search box' },
  { keys: 'Enter', label: 'Run the search' },
  { keys: 'Esc', label: 'Clear the search or close a menu/dialog' },
  { keys: '?', label: 'Show this shortcut list' },
  { keys: 'Tab', label: 'Move between controls' },
];

export default function KeyboardShortcutsDialog({ open, onClose }: KeyboardShortcutsDialogProps) {
  const titleId = useId();
  const dialogRef = useFocusTrap<HTMLDivElement>(open, onClose);

  if (!open || typeof document === 'undefined') return null;

  return ReactDOM.createPortal(
    <div
      className="modal-overlay"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        ref={dialogRef}
        className="modal-content"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
      >
        <div className="modal-header">
          <h2 id={titleId} className="modal-title">Keyboard shortcuts</h2>
          <button
            type="button"
            onClick={onClose}
            className="modal-close-btn min-w-11 min-h-11 flex items-center justify-center"
            aria-label="Close keyboard shortcuts"
          >
            <X className="w-5 h-5" aria-hidden="true" />
          </button>
        </div>
        <div className="modal-body">
          <dl className="space-y-3">
            {SHORTCUTS.map(shortcut => (
              <div key={shortcut.keys} className="flex items-center justify-between gap-4">
                <dt className="text-body">{shortcut.label}</dt>
                <dd>
                  <kbd
                    className="rounded-md border px-2 py-1 text-sm font-mono"
                    style={{
                      borderColor: 'var(--border-primary)',
                      background: 'var(--surface-secondary)',
                      color: 'var(--text-primary)',
                    }}
                  >
                    {shortcut.keys}
                  </kbd>
                </dd>
              </div>
            ))}
          </dl>
          <p className="text-meta">Shortcuts are ignored while typing in a field or when a dialog is open.</p>
        </div>
      </div>
    </div>,
    document.body,
  );
}
