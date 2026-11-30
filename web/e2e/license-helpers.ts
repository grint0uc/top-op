// Licence keys for the e2e: real Ed25519-signed keys for the `real` project (the server is started with
// TOPOP_LICENSE_PUBKEY = TEST_PUBKEY_HEX, see playwright.config.ts) and unsigned mock keys for web/mock.
import { createPrivateKey, createPublicKey, sign } from 'node:crypto';

// A fixed throwaway seed: the matching public key is only ever trusted by the e2e server process.
const SEED = '7f'.repeat(16) + '00'.repeat(16);
const PKCS8_ED25519_PREFIX = '302e020100300506032b657004220420';
const priv = createPrivateKey({ key: Buffer.from(PKCS8_ED25519_PREFIX + SEED, 'hex'), format: 'der', type: 'pkcs8' });

/** Raw public key (64 hex chars), the TOPOP_LICENSE_PUBKEY format. */
export const TEST_PUBKEY_HEX = (createPublicKey(priv).export({ format: 'der', type: 'spki' }) as Buffer).subarray(-32).toString('hex');

export interface Payload {
  v?: number;
  id?: string;
  licensee?: string;
  plan?: 'indie' | 'pro' | 'enterprise';
  seats?: number;
  kind?: 'subscription' | 'perpetual';
  issued?: string;
  expires?: string | null;
  updates_until?: string | null;
}

const payload = (p: Payload) => ({
  v: 1,
  id: 'lic-e2e',
  licensee: 'Demo Co',
  plan: 'pro',
  seats: 2,
  kind: 'subscription',
  issued: '2026-01-01',
  expires: '2099-12-31',
  updates_until: null,
  ...p,
});

/** A key the real server verifies (signature over the payload bytes, as topop/licensing.py). */
export function signedKey(p: Payload = {}): string {
  const raw = Buffer.from(JSON.stringify(payload(p)));
  return `TOPOP1.${raw.toString('base64url')}.${sign(null, raw, priv).toString('base64url')}`;
}

/** A key web/mock accepts (its signature part is the literal `mock-signature`). */
export function mockKey(p: Payload = {}): string {
  return `TOPOP1.${Buffer.from(JSON.stringify(payload(p))).toString('base64url')}.mock-signature`;
}

/** localStorage of a returning user: the first-run welcome dialog was already seen. */
export const WELCOME_SEEN = { name: 'topop.welcome.v1', value: 'seen' };
