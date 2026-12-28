#!/usr/bin/env node
// Authenticated streaming encryption for palpal database backups.
//
// Usage:
//   backup-crypt.mjs encrypt <keyfile>  < plaintext > encrypted
//   backup-crypt.mjs decrypt <keyfile>  < encrypted > plaintext
//   backup-crypt.mjs verify  <keyfile>  < encrypted  (decrypts and discards)
//   backup-crypt.mjs --help
//
// Format ("PALPALBK1"):
//   magic "PALPALBK1" (9 bytes)
//   repeated records:
//     4-byte big-endian plaintext length L (1..65536; 0 marks the final record)
//     12-byte random GCM nonce
//     L-byte ciphertext (omitted when L == 0)
//     16-byte GCM authentication tag
//   The final record has L == 0 and authenticates the end of stream; truncating
//   or appending bytes is detected. Each record's AAD binds the magic, record
//   sequence number, length, and final-record flag.
//
// Key files must be 32-byte keys encoded as 64 hex characters or base64 /
// base64url (with or without padding) and have permissions 600 or 400.
// Secrets are never written to stdout/stderr.

import { createCipheriv, createDecipheriv, randomBytes } from 'node:crypto';
import fs from 'node:fs';
import { once } from 'node:events';

const MAGIC = Buffer.from('PALPALBK1', 'ascii');
const CHUNK_SIZE = 64 * 1024;
const NONCE_LEN = 12;
const TAG_LEN = 16;

class CliError extends Error {}

function fail(message) {
  throw new CliError(message);
}

function usage() {
  return [
    'Usage: backup-crypt.mjs <encrypt|decrypt|verify> <keyfile>',
    '',
    '  encrypt  read plaintext on stdin, write authenticated ciphertext to stdout',
    '  decrypt  read ciphertext on stdin, write plaintext to stdout (fails closed on tamper)',
    '  verify   read ciphertext on stdin, verify it completely, write nothing',
  ].join('\n');
}

function loadKey(keyPath) {
  let stat;
  try {
    stat = fs.statSync(keyPath);
  } catch {
    fail(`key file not found: ${keyPath}`);
  }
  if (!stat.isFile()) {
    fail('key path must be a regular file');
  }
  const perms = stat.mode & 0o777;
  if (perms !== 0o600 && perms !== 0o400) {
    fail(`key file permissions must be 600 or 400 (got ${perms.toString(8)})`);
  }
  const raw = fs
    .readFileSync(keyPath, 'utf8')
    .replace(/^\uFEFF/, '')
    .trim();
  if (!raw) {
    fail('key file is empty');
  }

  let key = null;
  if (/^[0-9a-fA-F]{64}$/.test(raw)) {
    key = Buffer.from(raw, 'hex');
  } else if (/^[A-Za-z0-9+/_-]+={0,2}$/.test(raw)) {
    const normalized = raw.replace(/-/g, '+').replace(/_/g, '/');
    const padding = normalized.length % 4;
    if (padding === 1) {
      fail('key file is not valid base64 (32 bytes expected)');
    }
    const padded = padding === 0 ? normalized : normalized + '='.repeat(4 - padding);
    if (!/^[A-Za-z0-9+/]+={0,2}$/.test(padded)) {
      fail('key file is not valid base64 (32 bytes expected)');
    }
    key = Buffer.from(padded, 'base64');
    // Reject non-canonical encodings that Buffer.from silently repairs.
    if (key.toString('base64') !== padded) {
      fail('key file is not valid base64 (32 bytes expected)');
    }
  } else {
    fail('key file must contain 64 hex characters or a base64-encoded 32-byte key');
  }
  if (key.length !== 32) {
    fail('key file must decode to exactly 32 bytes');
  }
  return key;
}

function makeAad(seq, length, isFinal) {
  const aad = Buffer.alloc(MAGIC.length + 4 + 4 + 1);
  MAGIC.copy(aad, 0);
  aad.writeUInt32BE(seq >>> 0, MAGIC.length);
  aad.writeUInt32BE(length >>> 0, MAGIC.length + 4);
  aad.writeUInt8(isFinal ? 1 : 0, MAGIC.length + 8);
  return aad;
}

let stdoutBroken = false;
process.stdout.on('error', () => {
  stdoutBroken = true;
});

async function writeAll(buffer) {
  if (buffer.length === 0) return;
  if (stdoutBroken) fail('stdout is closed');
  const ok = process.stdout.write(buffer);
  if (!ok && !stdoutBroken) {
    try {
      await once(process.stdout, 'drain');
    } catch {
      fail('stdout is closed');
    }
  }
  if (stdoutBroken) fail('stdout is closed');
}

function encoderRecord(key, seq, plaintext, isFinal) {
  const length = plaintext.length;
  const nonce = randomBytes(NONCE_LEN);
  const cipher = createCipheriv('aes-256-gcm', key, nonce, { authTagLength: TAG_LEN });
  cipher.setAAD(makeAad(seq, length, isFinal));
  const ciphertext = cipher.update(plaintext);
  const finalCipher = cipher.final();
  const tag = cipher.getAuthTag();
  const body =
    finalCipher.length === 0 ? ciphertext : Buffer.concat([ciphertext, finalCipher]);

  const lengthPrefix = Buffer.alloc(4);
  lengthPrefix.writeUInt32BE(length, 0);
  return Buffer.concat([lengthPrefix, nonce, body, tag]);
}

async function encrypt(key) {
  await writeAll(MAGIC);
  let seq = 0;
  let pending = Buffer.alloc(0);

  for await (const rawChunk of process.stdin) {
    const chunk = Buffer.isBuffer(rawChunk) ? rawChunk : Buffer.from(rawChunk);
    pending = pending.length === 0 ? chunk : Buffer.concat([pending, chunk]);
    while (pending.length >= CHUNK_SIZE) {
      const part = pending.subarray(0, CHUNK_SIZE);
      pending = pending.subarray(CHUNK_SIZE);
      await writeAll(encoderRecord(key, seq, part, false));
      seq = (seq + 1) >>> 0;
    }
  }
  if (pending.length > 0) {
    await writeAll(encoderRecord(key, seq, pending, false));
    seq = (seq + 1) >>> 0;
  }
  // Authenticated end-of-stream marker (L == 0).
  await writeAll(encoderRecord(key, seq, Buffer.alloc(0), true));
}

class StdinReader {
  constructor(stream) {
    this.iterator = stream[Symbol.asyncIterator]();
    this.buffer = Buffer.alloc(0);
    this.offset = 0;
    this.eof = false;
  }

  async ensure(n) {
    while (this.buffer.length - this.offset < n) {
      if (this.offset > 0) {
        this.buffer = this.buffer.subarray(this.offset);
        this.offset = 0;
      }
      const { value, done } = await this.iterator.next();
      if (done) {
        this.eof = true;
        return this.buffer.length - this.offset >= n;
      }
      if (value && value.length > 0) {
        const chunk = Buffer.isBuffer(value) ? value : Buffer.from(value);
        this.buffer =
          this.buffer.length === 0 ? chunk : Buffer.concat([this.buffer, chunk]);
      }
    }
    return true;
  }

  async hasMoreData() {
    if (this.buffer.length - this.offset > 0) return true;
    while (true) {
      const { value, done } = await this.iterator.next();
      if (done) {
        this.eof = true;
        return false;
      }
      if (value && value.length > 0) return true;
    }
  }

  take(n) {
    if (this.buffer.length - this.offset < n) {
      fail('truncated backup');
    }
    const out = this.buffer.subarray(this.offset, this.offset + n);
    this.offset += n;
    return out;
  }
}

async function decryptOrVerify(key, emit) {
  const reader = new StdinReader(process.stdin);
  if (!(await reader.ensure(MAGIC.length))) {
    fail('not a palpal encrypted backup (missing magic header)');
  }
  const magic = reader.take(MAGIC.length);
  if (!magic.equals(MAGIC)) {
    fail('not a palpal encrypted backup (bad magic header)');
  }

  let seq = 0;
  while (true) {
    if (!(await reader.ensure(4))) {
      fail('truncated backup (missing authenticated final record)');
    }
    const length = reader.take(4).readUInt32BE(0);
    if (length > CHUNK_SIZE) {
      fail('corrupted backup (invalid chunk length)');
    }
    if (!(await reader.ensure(NONCE_LEN + length + TAG_LEN))) {
      fail('truncated backup');
    }
    const nonce = reader.take(NONCE_LEN);
    const ciphertext = reader.take(length);
    const tag = reader.take(TAG_LEN);
    const isFinal = length === 0;

    let plaintext;
    try {
      const decipher = createDecipheriv('aes-256-gcm', key, nonce, {
        authTagLength: TAG_LEN,
      });
      decipher.setAAD(makeAad(seq, length, isFinal));
      decipher.setAuthTag(tag);
      const first = decipher.update(ciphertext);
      const final = decipher.final();
      plaintext = final.length === 0 ? first : Buffer.concat([first, final]);
    } catch {
      fail('authentication failed (wrong key or corrupted/tampered backup)');
    }

    if (isFinal) {
      if (await reader.hasMoreData()) {
        fail('corrupted backup (trailing data after final record)');
      }
      break;
    }

    if (emit) {
      await writeAll(plaintext);
    }
    seq = (seq + 1) >>> 0;
  }
}

async function main() {
  const args = process.argv.slice(2);
  if (args.length === 1 && (args[0] === '-h' || args[0] === '--help')) {
    process.stdout.write(`${usage()}\n`);
    return;
  }
  if (args.length !== 2) {
    process.stderr.write(`${usage()}\n`);
    process.exitCode = 2;
    return;
  }
  const [command, keyPath] = args;
  if (!['encrypt', 'decrypt', 'verify'].includes(command)) {
    process.stderr.write(`Unknown command: ${command}\n${usage()}\n`);
    process.exitCode = 2;
    return;
  }
  const key = loadKey(keyPath);
  if (command === 'encrypt') {
    await encrypt(key);
  } else {
    await decryptOrVerify(key, command === 'decrypt');
  }
}

main().catch((err) => {
  if (err instanceof CliError) {
    process.stderr.write(`backup-crypt: ${err.message}\n`);
  } else if (err && (err.code === 'EPIPE' || err.code === 'ERR_STREAM_PREMATURE_CLOSE')) {
    process.stderr.write('backup-crypt: output pipe closed\n');
  } else {
    process.stderr.write(
      `backup-crypt: ${err && err.message ? err.message : 'operation failed'}\n`,
    );
  }
  process.exit(1);
});
