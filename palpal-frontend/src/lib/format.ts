const DATE_ONLY_RE = /^(\d{4})-(\d{2})-(\d{2})$/;

const SHORT_DATE = new Intl.DateTimeFormat('en-US', {
  year: 'numeric',
  month: 'short',
  day: 'numeric',
});

const LONG_DATE = new Intl.DateTimeFormat('en-US', {
  year: 'numeric',
  month: 'long',
  day: 'numeric',
});

/** Parse a date or YYYY-MM-DD string without shifting date-only values by timezone. */
export function parseDateValue(value: string | number | Date): Date | null {
  if (value instanceof Date) return Number.isNaN(value.getTime()) ? null : value;
  if (typeof value === 'number') {
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? null : date;
  }
  const trimmed = value.trim();
  if (!trimmed) return null;
  const dateOnly = DATE_ONLY_RE.exec(trimmed);
  if (dateOnly) {
    const date = new Date(
      Number(dateOnly[1]),
      Number(dateOnly[2]) - 1,
      Number(dateOnly[3]),
    );
    return Number.isNaN(date.getTime()) ? null : date;
  }
  const date = new Date(trimmed);
  return Number.isNaN(date.getTime()) ? null : date;
}

export function formatShortDate(value: string | number | Date): string {
  const date = parseDateValue(value);
  return date ? SHORT_DATE.format(date) : '';
}

export function formatLongDate(value: string | number | Date): string {
  const date = parseDateValue(value);
  return date ? LONG_DATE.format(date) : '';
}

function calendarDayNumber(date: Date): number {
  return Math.floor(
    Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()) / (24 * 60 * 60 * 1000),
  );
}

/** Format a timestamp relative to local calendar days, falling back to a short date. */
export function formatRelativeDate(
  value: string | number | Date,
  now: Date = new Date(),
): string {
  const date = parseDateValue(value);
  if (!date) return '';
  const diffDays = calendarDayNumber(now) - calendarDayNumber(date);

  if (diffDays === 0) return 'Today';
  if (diffDays === 1) return 'Yesterday';
  if (diffDays > 1 && diffDays < 7) return `${diffDays} days ago`;
  if (diffDays >= 7 && diffDays < 30) {
    const weeks = Math.floor(diffDays / 7);
    return `${weeks} week${weeks > 1 ? 's' : ''} ago`;
  }
  if (diffDays >= 30 && diffDays < 365) {
    const months = Math.floor(diffDays / 30);
    return `${months} month${months > 1 ? 's' : ''} ago`;
  }
  return formatShortDate(date);
}
