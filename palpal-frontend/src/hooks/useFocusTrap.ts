'use client';

import { useEffect, useRef } from 'react';

const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), '
  + 'textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/**
 * Trap keyboard focus inside a dialog/drawer while active, lock background
 * scrolling, handle Escape, and restore focus to the previously focused
 * element on close.
 *
 * If focus moves into a nested dialog (e.g. a Modal opened from a drawer), this
 * trap steps aside so the topmost dialog owns Tab/Escape handling.
 */
export function useFocusTrap<T extends HTMLElement = HTMLElement>(
  active: boolean,
  onEscape?: () => void,
) {
  const containerRef = useRef<T>(null);
  const onEscapeRef = useRef(onEscape);

  useEffect(() => {
    onEscapeRef.current = onEscape;
  }, [onEscape]);

  useEffect(() => {
    if (!active) return;
    const container = containerRef.current;
    if (!container) return;

    const previouslyFocused = document.activeElement as HTMLElement | null;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';

    // Hide background siblings from assistive tech while the dialog is open.
    // Portaled dialogs are direct children of <body>, so every other top-level
    // child can be made inert without affecting the dialog itself.
    const inerted: HTMLElement[] = [];
    const containerTopLevel = Array.from(document.body.children).find(
      (child): child is HTMLElement => child.contains(container),
    );
    if (containerTopLevel) {
      for (const child of Array.from(document.body.children)) {
        if (child === containerTopLevel || !(child instanceof HTMLElement)) continue;
        if (child.inert) continue;
        child.inert = true;
        inerted.push(child);
      }
    }

    const focusables = () =>
      container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR);
    (focusables()[0] ?? container).focus();

    const handleKeyDown = (event: KeyboardEvent) => {
      // A nested dialog above this one currently owns focus.
      if (!container.contains(document.activeElement)) return;

      if (event.key === 'Escape') {
        if (onEscapeRef.current) {
          event.preventDefault();
          onEscapeRef.current();
        }
        return;
      }
      if (event.key !== 'Tab') return;

      const items = focusables();
      if (items.length === 0) {
        event.preventDefault();
        container.focus();
        return;
      }
      const first = items[0];
      const last = items[items.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('keydown', handleKeyDown);
      for (const element of inerted) element.inert = false;
      document.body.style.overflow = previousOverflow;
      if (previouslyFocused?.isConnected) {
        previouslyFocused.focus?.();
      } else {
        document.getElementById('main-content')?.focus?.();
      }
    };
  }, [active]);

  return containerRef;
}
