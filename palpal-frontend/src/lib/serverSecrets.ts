import 'server-only';
import { readFileSync } from 'fs';

export type SecretResolution =
  | { value: string }
  | { error: string };

/**
 * Resolve a server secret from a Docker/Podman secret file when `<NAME>_FILE`
 * is configured, otherwise fall back to the plain `<NAME>` environment variable.
 * Secret files are read at call time (not module load) and a configured but
 * unreadable/empty file fails closed rather than silently falling back.
 */
export function resolveSecret(
  name: string,
  env: Record<string, string | undefined> = process.env,
): SecretResolution | null {
  const filePath = env[`${name}_FILE`]?.trim();
  if (filePath) {
    try {
      const raw = readFileSync(filePath, 'utf8');
      const value = raw.replace(/\r?\n$/, '');
      if (!value.trim()) {
        return { error: `${name}_FILE (${filePath}) is empty` };
      }
      return { value };
    } catch {
      return { error: `${name}_FILE (${filePath}) could not be read` };
    }
  }
  const value = env[name];
  if (value === undefined) return null;
  return { value };
}

export function getSecret(
  name: string,
  env: Record<string, string | undefined> = process.env,
): string | undefined {
  const resolved = resolveSecret(name, env);
  return resolved && 'value' in resolved ? resolved.value : undefined;
}
