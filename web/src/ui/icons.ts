// 16 px line icons, drawn in-house (no icon library). Each entry is the inner markup of a 0 0 16 16 viewBox;
// `.f` paths are a face fill (the face a view preset looks at).
const SVG_NS = 'http://www.w3.org/2000/svg';

const ISO = '<path d="M8 2.5l5 2.75v5.5L8 13.5 3 10.75v-5.5z M3 5.25L8 8l5-2.75 M8 8v5.5"/>';
const ISO_OUTLINE = '<path d="M8 2.5l5 2.75v5.5L8 13.5 3 10.75v-5.5z M3 5.25L8 8l5-2.75"/>';
/** The brand mark: a small red truss (what the optimizer makes), no background. */
const MARK = '<path d="M1.5 13h13M1.5 13L5 6.5h6l3.5 6.5M5 6.5 8 13l3-6.5" stroke="#e0201b" stroke-width="1.5"/>';
const KEEP = '<rect x="3" y="3" width="10" height="10" stroke-dasharray="2 1.5"/>';

export const ICONS = {
  caret: '<path d="M6 4l4 4-4 4"/>',
  list: '<rect x="2.5" y="3.5" width="11" height="9" rx="1"/><path d="M6.5 3.5v9"/>',
  iso: ISO,
  top: `${ISO}<path class="f" d="M8 2.5l5 2.75L8 8 3 5.25z"/>`,
  front: `${ISO}<path class="f" d="M3 5.25L8 8v5.5L3 10.75z"/>`,
  right: `${ISO}<path class="f" d="M13 5.25L8 8v5.5l5-2.75z"/>`,
  fit: '<path d="M2.5 6V2.5H6 M10 2.5h3.5V6 M13.5 10v3.5H10 M6 13.5H2.5V10"/>',
  labels:
    '<rect x="7" y="3.5" width="6.5" height="5" rx=".5"/><path d="M7 8.5l-2.5 2.5"/><circle cx="3.5" cy="12" r="1.25" fill="currentColor"/>',
  ghost: `${ISO_OUTLINE}<path d="M3 10.75L8 8l5 2.75" stroke-dasharray="1.5 1.5"/>`,
  result: '<path d="M2.5 12.5h11 M2.5 12.5L6 4.5l3.5 8 3.5-8 M6 4.5h7"/>',
  density:
    '<rect x="3" y="3" width="4.5" height="4.5"/><rect x="8.5" y="3" width="4.5" height="4.5" class="f"/><rect x="3" y="8.5" width="4.5" height="4.5" class="f"/><rect x="8.5" y="8.5" width="4.5" height="4.5"/>',
  refresh: '<path d="M13.5 8a5.5 5.5 0 1 1-1.6-3.9M13.5 2.5v3h-3"/>',
  part: `${ISO}<path class="f" d="M8 2.5l5 2.75L8 8 3 5.25z"/>`,
  'face-plane': '<path d="M4.5 4.5h9l-2 7h-9z"/>',
  'face-cyl': '<ellipse cx="8" cy="4.5" rx="4.5" ry="1.75"/><path d="M3.5 4.5v7M12.5 4.5v7M3.5 11.5a4.5 1.75 0 0 0 9 0"/>',
  'face-other': '<circle cx="8" cy="8" r="5.5"/><path d="M2.5 8a5.5 2 0 0 0 11 0"/>',
  'body-ref': '<rect x="3" y="3" width="10" height="10"/>',
  'body-keepin': KEEP,
  'body-keepout': `${KEEP}<path d="M3 9l6-6M3 13l10-10M7 13l6-6"/>`,
  load: '<path d="M2.5 2.5l7 7 M9.5 5.5v4h-4 M8 13.5l5.5-5.5"/>',
  support: '<path d="M8 4l4 6H4z M2.5 12.5h11 M4 12.5l-1.5 1.5M7 12.5l-1.5 1.5M10 12.5l-1.5 1.5M13 12.5l-1.5 1.5"/>',
  'region-member': '<path d="M4 12L12 4"/><circle cx="4" cy="12" r="1.5"/><circle cx="12" cy="4" r="1.5"/>',
  'region-node': '<circle cx="8" cy="8" r="2"/><path d="M8 6V2.5M6.3 9L3 11M9.7 9L13 11"/>',
  'region-plate': '<path d="M2.5 10.5L6 4.5H13.5L10 10.5Z"/>',
  mark: MARK,
} as const;

export type IconName = keyof typeof ICONS;

export function icon(name: IconName, cls = ''): SVGSVGElement {
  const svg = document.createElementNS(SVG_NS, 'svg');
  const attrs: Record<string, string> = {
    width: '16',
    height: '16',
    viewBox: '0 0 16 16',
    'aria-hidden': 'true',
    focusable: 'false',
    fill: 'none',
    stroke: 'currentColor',
    'stroke-width': '1.25',
    'stroke-linecap': 'round',
    'stroke-linejoin': 'round',
  };
  for (const [k, v] of Object.entries(attrs)) svg.setAttribute(k, v);
  svg.setAttribute('class', `ico${cls ? ` ${cls}` : ''}`);
  svg.innerHTML = ICONS[name];
  return svg;
}

const isIcon = (s: string | undefined): s is IconName => !!s && s in ICONS;

/** Put the icon named by `data-icon` into every such element (the toolbar buttons). */
export function mountIcons(root: ParentNode): void {
  for (const el of root.querySelectorAll<HTMLElement>('[data-icon]')) {
    const name = el.dataset.icon;
    if (isIcon(name) && !el.querySelector('svg')) el.prepend(icon(name));
  }
}
