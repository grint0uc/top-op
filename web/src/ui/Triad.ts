// The X/Y/Z orientation triad in the corner of the view. Monochrome: red and green already mean load and keep-in.
import * as THREE from 'three';

const SVG_NS = 'http://www.w3.org/2000/svg';
/** axis line length and the least distance of a letter from the centre / another letter (px) */
const LEN = 18;
const MIN = 11;
const AXES: [string, THREE.Vector3][] = [
  ['X', new THREE.Vector3(1, 0, 0)],
  ['Y', new THREE.Vector3(0, 1, 0)],
  ['Z', new THREE.Vector3(0, 0, 1)],
];

export class Triad {
  private readonly parts: { g: SVGGElement; line: SVGLineElement; text: SVGTextElement }[] = [];
  private last = '';

  constructor(private readonly svg: SVGSVGElement) {
    for (const [name] of AXES) {
      const g = document.createElementNS(SVG_NS, 'g');
      const line = document.createElementNS(SVG_NS, 'line');
      line.setAttribute('x1', '0');
      line.setAttribute('y1', '0');
      const text = document.createElementNS(SVG_NS, 'text');
      text.textContent = name;
      text.setAttribute('text-anchor', 'middle');
      text.setAttribute('dominant-baseline', 'central');
      g.append(line, text);
      svg.append(g);
      this.parts.push({ g, line, text });
    }
  }

  update(camera: THREE.Camera): void {
    const q = camera.quaternion.clone().invert();
    const key = q.toArray().map((v) => v.toFixed(4)).join();
    if (key === this.last) return;
    this.last = key;
    const vs = AXES.map(([, a], i) => ({ i, v: a.clone().applyQuaternion(q) }));
    // letters sit past the line end, at least MIN from the centre and from each other (a foreshortened axis
    // would otherwise stack its letter on a neighbour's); an axis pointing at the viewer drops its letter
    const at: { x: number; y: number; show: boolean }[] = vs.map(({ v }) => {
      const r = Math.hypot(v.x, v.y);
      const d = r < 1e-6 ? 0 : Math.max(MIN, LEN * r + 7) / r;
      return { x: v.x * d, y: -v.y * d, show: r > 0.3 };
    });
    for (let pass = 0; pass < 4; pass++) {
      for (let a = 0; a < 3; a++)
        for (let b = a + 1; b < 3; b++) {
          const A = at[a]!;
          const B = at[b]!;
          if (!A.show || !B.show) continue;
          const dx = B.x - A.x;
          const dy = B.y - A.y;
          const dist = Math.hypot(dx, dy);
          if (dist >= MIN || dist < 1e-6) continue;
          const push = (MIN - dist) / 2 / dist;
          A.x -= dx * push;
          A.y -= dy * push;
          B.x += dx * push;
          B.y += dy * push;
        }
    }
    for (const { i, v } of vs) {
      const p = this.parts[i]!;
      p.line.setAttribute('x2', (v.x * LEN).toFixed(2));
      p.line.setAttribute('y2', (-v.y * LEN).toFixed(2));
      p.text.setAttribute('x', at[i]!.x.toFixed(2));
      p.text.setAttribute('y', at[i]!.y.toFixed(2));
      p.text.style.display = at[i]!.show ? '' : 'none';
    }
    // painter order: the axis pointing furthest away first
    vs.sort((a, b) => a.v.z - b.v.z);
    for (const { i } of vs) this.svg.append(this.parts[i]!.g);
  }
}
