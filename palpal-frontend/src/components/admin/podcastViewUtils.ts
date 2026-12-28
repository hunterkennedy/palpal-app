export interface SourceForm {
  id: string | null;
  name: string;
  site: string;
  url: string;
  exclude: string;
  enabled: boolean;
}

export const EMPTY_SOURCE: SourceForm = {
  id: null,
  name: '',
  site: 'youtube',
  url: '',
  exclude: '',
  enabled: true,
};

export function toSlug(value: string): string {
  return value
    .toLowerCase()
    .trim()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '');
}
