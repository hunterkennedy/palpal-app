const ISO_DATE_RE = /^(\d{4})-(\d{2})-(\d{2})$/;

/** True only for a real calendar date in YYYY-MM-DD form. */
export function isValidIsoDate(value: string): boolean {
  const match = ISO_DATE_RE.exec(value.trim());
  if (!match) return false;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const date = new Date(Date.UTC(year, month - 1, day));
  return (
    date.getUTCFullYear() === year &&
    date.getUTCMonth() === month - 1 &&
    date.getUTCDate() === day
  );
}

/**
 * Validate a custom date window. Returns a user-facing message, or null when
 * the range is complete, valid, and ordered.
 */
export function validateCustomDateRange(startDate: string, endDate: string): string | null {
  const start = startDate.trim();
  const end = endDate.trim();

  if (!start && !end) return 'Choose both a start date and an end date.';
  if (!start) return 'Choose a start date.';
  if (!end) return 'Choose an end date.';
  if (!isValidIsoDate(start)) return 'Enter a valid start date.';
  if (!isValidIsoDate(end)) return 'Enter a valid end date.';
  if (start > end) return 'Start date must be on or before end date.';
  return null;
}

export function isValidCustomDateRange(startDate: string, endDate: string): boolean {
  return validateCustomDateRange(startDate, endDate) === null;
}
