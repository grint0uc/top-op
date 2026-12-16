// Product metadata: version, licence status (soft: nothing is ever blocked) and the built-in samples. Not part of
// the project document; fetched once at start and refreshed after a licence change.
import { create } from 'zustand';
import { type About, ApiError, type ExampleInfo, type LicenseStatus, api } from '../api/client';

export const REPO_URL = 'https://github.com/grint0uc/top-op';
export const PRICING_URL = `${REPO_URL}/blob/main/PRICING.md`;
export const COMMERCIAL_URL = `${REPO_URL}/blob/main/COMMERCIAL-LICENSE.md`;
export const LICENSE_URL = `${REPO_URL}/blob/main/LICENSE`;
export const USER_GUIDE_URL = `${REPO_URL}/blob/main/docs/USER_GUIDE.md`;
export const ISSUES_URL = `${REPO_URL}/issues`;
export const COMMERCIAL_ISSUE_URL = `${REPO_URL}/issues/new?title=${encodeURIComponent('Commercial license')}`;

interface MetaState {
  about: About | null;
  /** /api/about could not be read (an older server, or the engine is not running) */
  aboutError: string | null;
  examples: ExampleInfo[] | null;
  examplesError: string | null;
}

export const useMeta = create<MetaState>()(() => ({ about: null, aboutError: null, examples: null, examplesError: null }));

const text = (e: unknown) => (e instanceof Error ? e.message : String(e));

export async function loadAbout(): Promise<void> {
  try {
    useMeta.setState({ about: await api.about(), aboutError: null });
  } catch (e) {
    useMeta.setState({ aboutError: text(e) });
  }
}

export async function loadExamples(): Promise<void> {
  if (useMeta.getState().examples) return;
  try {
    useMeta.setState({ examples: await api.listExamples(), examplesError: null });
  } catch (e) {
    useMeta.setState({ examplesError: text(e) });
  }
}

const setLicense = (license: LicenseStatus) => {
  const about = useMeta.getState().about;
  if (about) useMeta.setState({ about: { ...about, license } });
  else void loadAbout();
};

/** Verify and store a key. Resolves to the new status, or throws ApiError with a readable message (invalid key). */
export async function activateLicense(key: string): Promise<LicenseStatus> {
  const st = await api.activateLicense(key);
  setLicense(st);
  return st;
}

export async function removeLicense(): Promise<LicenseStatus> {
  const st = await api.deactivateLicense();
  setLicense(st);
  return st;
}

export const PLAN_LABEL: Record<NonNullable<LicenseStatus['plan']>, string> = { indie: 'Indie', pro: 'Pro', enterprise: 'Enterprise' };

/** Short label for the status-bar badge. */
export function licenseLabel(l: LicenseStatus | null | undefined): string {
  if (!l || l.status === 'noncommercial') return 'Non-commercial use';
  if (l.status === 'valid') return `${l.plan ? PLAN_LABEL[l.plan] : 'Licensed'}${l.licensee ? ` · ${l.licensee}` : ''}`;
  if (l.status === 'expired') return 'Licence expired';
  if (l.status === 'not_covered') return 'Licence: newer version';
  return 'Licence key invalid';
}

/** One sentence on what the state means for the user (the server's `message` carries the specifics). */
export function licenseMeaning(l: LicenseStatus | null | undefined): string {
  if (!l || l.status === 'noncommercial')
    return 'Free for non-commercial use (PolyForm Noncommercial). Commercial use needs a licence: see the plans.';
  if (l.status === 'valid') return 'Licensed for commercial use. Thank you for supporting top-op.';
  if (l.status === 'expired') return 'The subscription has ended: top-op keeps working, but commercial use needs a renewal.';
  if (l.status === 'not_covered')
    return 'The key covers earlier releases: keep using one of those commercially, or renew updates for this one.';
  return 'The stored key could not be verified: top-op runs as the non-commercial edition until a valid key is entered.';
}

/** Message of an activation failure: the server's 422 text ("invalid licence key: ..."), or what went wrong. */
export function activationError(e: unknown): { text: string; details: string | null } {
  if (e instanceof ApiError) return { text: e.message, details: e.details };
  return { text: text(e), details: null };
}
