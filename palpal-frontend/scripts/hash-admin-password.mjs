#!/usr/bin/env node
// Generate an ADMIN_PASSWORD_HASH value for the palpal admin login.
//
// Preferred (keeps the password out of shell history/argv):
//   read -rsp "Admin password: " PW; echo
//   printf '%s' "$PW" | npm run --silent hash-password
//
// Or pass it as an argument (be aware of shell history):
//   npm run hash-password -- "your-password"
import { randomBytes, scryptSync } from 'node:crypto';

const N = 16384;
const R = 8;
const P = 1;
const KEY_LENGTH = 64;

async function readPassword() {
  if (process.argv.length > 2) return process.argv.slice(2).join(' ');
  if (!process.stdin.isTTY) {
    const chunks = [];
    for await (const chunk of process.stdin) chunks.push(Buffer.from(chunk));
    let value = Buffer.concat(chunks).toString('utf8');
    if (value.endsWith('\n')) value = value.slice(0, -1);
    if (value.endsWith('\r')) value = value.slice(0, -1);
    return value;
  }
  return '';
}

const password = await readPassword();
if (!password) {
  console.error(
    'Usage: printf \'%s\' "$PW" | npm run --silent hash-password\n' +
    '   or: npm run hash-password -- "your-password"',
  );
  process.exit(1);
}

const salt = randomBytes(16);
const hash = scryptSync(password.normalize('NFKC'), salt, KEY_LENGTH, {
  N,
  r: R,
  p: P,
  maxmem: 256 * 1024 * 1024,
});
console.log(`scrypt:${N}:${R}:${P}:${salt.toString('base64url')}:${hash.toString('base64url')}`);
