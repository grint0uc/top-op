// Unit systems (labels only: the solver is unit-free, so every value is entered and reported in one consistent
// system) and material presets. Presets set E and nu; the yield strength is only used for the safety-factor helper.
import type { UnitSystem } from '../ui/uiStore';

export interface UnitLabels {
  length: string;
  force: string;
  stress: string;
  /** compliance = force x length */
  energy: string;
  /** MPa -> this system's stress unit */
  perMPa: number;
  title: string;
}

export const UNITS: Record<UnitSystem, UnitLabels> = {
  'mm-N-MPa': { length: 'mm', force: 'N', stress: 'MPa', energy: 'N·mm', perMPa: 1, title: 'mm · N · MPa' },
  'm-N-Pa': { length: 'm', force: 'N', stress: 'Pa', energy: 'N·m', perMPa: 1e6, title: 'm · N · Pa' },
  'in-lbf-psi': { length: 'in', force: 'lbf', stress: 'psi', energy: 'lbf·in', perMPa: 145.0377, title: 'in · lbf · psi' },
};

export const UNIT_ORDER: UnitSystem[] = ['mm-N-MPa', 'm-N-Pa', 'in-lbf-psi'];

export interface MaterialPreset {
  id: string;
  label: string;
  /** Young's modulus, MPa */
  E: number;
  nu: number;
  /** yield (0.2 % proof) strength, MPa; typical datasheet values, check your supplier's */
  yield: number;
  /** kg/m^3 */
  density: number;
}

export const MATERIALS: MaterialPreset[] = [
  { id: 's235', label: 'Steel S235', E: 210_000, nu: 0.3, yield: 235, density: 7850 },
  { id: 's355', label: 'Steel S355', E: 210_000, nu: 0.3, yield: 355, density: 7850 },
  { id: 'al6061', label: 'Aluminium 6061-T6', E: 68_900, nu: 0.33, yield: 276, density: 2700 },
  { id: 'ti64', label: 'Titanium Ti-6Al-4V', E: 113_800, nu: 0.342, yield: 880, density: 4430 },
  { id: 'pla', label: 'PLA (printed)', E: 3_500, nu: 0.36, yield: 50, density: 1240 },
  { id: 'petg', label: 'PETG (printed)', E: 2_100, nu: 0.38, yield: 50, density: 1270 },
  { id: 'pa12', label: 'Nylon PA12 (SLS)', E: 1_700, nu: 0.39, yield: 48, density: 1010 },
];

const close = (a: number, b: number) => Math.abs(a - b) <= 1e-6 * Math.max(Math.abs(a), Math.abs(b));

/** E of a preset in the given unit system. */
export const presetE = (m: MaterialPreset, u: UnitSystem): number => m.E * UNITS[u].perMPa;
export const presetYield = (m: MaterialPreset, u: UnitSystem): number => m.yield * UNITS[u].perMPa;

/** The preset whose E and nu (in this unit system) the material has, if any; the S235 / S355 tie goes to the first. */
export function matchPreset(material: { E: number; nu: number }, u: UnitSystem, preferId?: string | null): MaterialPreset | null {
  const hits = MATERIALS.filter((m) => close(presetE(m, u), material.E) && close(m.nu, material.nu));
  return hits.find((m) => m.id === preferId) ?? hits[0] ?? null;
}

/** Short number for labels: 235, 0.67, 2.1e+5. */
export const short = (v: number): string => (Math.abs(v) >= 1e5 || (v !== 0 && Math.abs(v) < 1e-3) ? v.toExponential(2) : String(Math.round(v * 1000) / 1000));
