export const RANGES = [7, 30, 90, 180];

export function pct(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return '0%';
  return `${(value * 100).toFixed(value < 0.1 ? 1 : 0)}%`;
}

export function csvCell(value: string | number | boolean | null | undefined): string {
  let text = value === null || value === undefined ? '' : String(value);
  // Prevent spreadsheet formula injection from user-controlled query text.
  // Match conductor's behavior: ignore leading whitespace when looking for a
  // formula prefix, then neutralize the original cell value.
  const stripped = text.replace(/^\s+/, '');
  if (stripped && /^[=+\-@\t\r]/.test(stripped)) text = `'${text}`;
  return `"${text.replace(/"/g, '""')}"`;
}

export function downloadCsv(
  filename: string,
  headers: string[],
  rows: Array<Array<string | number | boolean | null | undefined>>,
) {
  const escape = csvCell;
  const csv = [headers, ...rows].map((row) => row.map(escape).join(',')).join('\n');
  const blob = new Blob([`\uFEFF${csv}`], { type: 'text/csv;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = filename;
  anchor.click();
  URL.revokeObjectURL(url);
}
