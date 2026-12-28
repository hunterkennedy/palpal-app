import { describe, expect, it } from 'vitest';
import { csvCell, pct } from './analyticsUtils';

describe('admin CSV cell escaping', () => {
  it('neutralizes formula prefixes including after leading whitespace', () => {
    expect(csvCell('=SUM(A1:A2)')).toBe('"\'=SUM(A1:A2)"');
    expect(csvCell('  =SUM(A1:A2)')).toBe('"\'  =SUM(A1:A2)"');
    expect(csvCell('\t@evil')).toBe(`"'${'\t'}@evil"`);
    expect(csvCell('+cmd')).toBe('"\'+cmd"');
    expect(csvCell('-1')).toBe('"\'-1"');
    expect(csvCell('normal title')).toBe('"normal title"');
    expect(csvCell('say "hi"')).toBe('"say ""hi"""');
    expect(csvCell(null)).toBe('""');
  });

  it('formats percentages safely', () => {
    expect(pct(0.25)).toBe('25%');
    expect(pct(Number.NaN)).toBe('0%');
  });
});
