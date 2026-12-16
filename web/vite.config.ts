import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { defineConfig, type Plugin } from 'vite';

// The viewer ships as ONE self-contained HTML file: MCP Apps hosts load a single ui:// resource and the default
// host CSP allows inline scripts and styles but no network. Outputs (committed, checked by `make static-check`):
//   <out>/viewer/index.html   the viewer (MCP App resource ui://topop/viewer.html and GET /viewer)
//   <out>/static/index.html   what `topop serve` shows at /: a redirect to /viewer
// <out> is ../topop/server unless TOPOP_BUILD_OUT says otherwise (static-check builds into a temp dir).
const OUT = resolve(process.env.TOPOP_BUILD_OUT ?? resolve(import.meta.dirname, '../topop/server'));
const PORT = Number(process.env.VITE_PORT ?? 5173);

const REDIRECT = `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="refresh" content="0; url=/viewer">
<title>top-op</title>
</head>
<body>
<p><a href="/viewer">top-op viewer</a> (the API is under <a href="/docs">/docs</a>)</p>
</body>
</html>
`;

/** The licence texts of every npm package bundled into the page (MIT / Apache-2.0 want them shipped with copies),
 *  identical texts once, as one HTML comment at the top of the file. */
function notices(moduleIds: Iterable<string>): string {
  const pkgs = new Set<string>();
  for (const id of moduleIds) {
    const m = /node_modules[\\/]((?:@[^\\/]+[\\/])?[^\\/]+)/.exec(id);
    if (m) pkgs.add(m[1]!.replace(/\\/g, '/'));
  }
  const byText = new Map<string, string[]>();
  for (const name of [...pkgs].sort()) {
    const dir = resolve(import.meta.dirname, 'node_modules', name);
    const pj = JSON.parse(readFileSync(resolve(dir, 'package.json'), 'utf8')) as { version: string; license?: string };
    const file = ['LICENSE', 'LICENSE.md', 'LICENSE.txt'].map((f) => resolve(dir, f)).find((f) => existsSync(f));
    const text = file ? readFileSync(file, 'utf8').trim() : `(no licence file shipped; package.json says ${pj.license ?? 'unknown'})`;
    const key = text.replace(/-->/g, '- ->');
    byText.set(key, [...(byText.get(key) ?? []), `${name}@${pj.version} (${pj.license ?? 'see below'})`]);
  }
  const parts = [...byText].map(([text, names]) => `==== ${names.join(', ')} ====\n${text}`);
  return `<!--\ntop-op viewer. Third-party software bundled into this file and its licences:\n\n${parts.join('\n\n')}\n-->\n`;
}

/** Inline every emitted script and stylesheet into index.html and drop the separate files. */
function singleFile(): Plugin {
  // `</script` or `<!--` inside an inline script would end or confuse the script element; both stay valid JS escaped
  const safe = (code: string) => code.replace(/<\/(script)/gi, '<\\/$1').replace(/<!--/g, '<\\!--');
  return {
    name: 'topop-single-file',
    enforce: 'post',
    generateBundle(_opts, bundle) {
      const html = bundle['index.html'];
      if (!html || html.type !== 'asset') return;
      let page = String(html.source);
      const modules: string[] = [];
      for (const [name, item] of Object.entries(bundle)) {
        if (item.type === 'chunk') {
          modules.push(...item.moduleIds);
          const re = new RegExp(`<script type="module" crossorigin src="[^"]*${name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}"></script>`);
          if (!re.test(page)) throw new Error(`single-file: no script tag for ${name}`);
          page = page.replace(re, () => `<script type="module">${safe(item.code)}</script>`);
          delete bundle[name];
        } else if (name.endsWith('.css')) {
          const re = new RegExp(`<link rel="stylesheet" crossorigin href="[^"]*${name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}">`);
          if (!re.test(page)) throw new Error(`single-file: no stylesheet link for ${name}`);
          page = page.replace(re, () => `<style>${String(item.source)}</style>`);
          delete bundle[name];
        }
      }
      const left = Object.keys(bundle).filter((k) => k !== 'index.html');
      if (left.length) throw new Error(`single-file: files left over: ${left.join(', ')}`);
      html.source = page.replace(/^<!doctype html>\n/i, (d) => d + notices(modules));
    },
    writeBundle() {
      const dir = resolve(OUT, 'static');
      // the old workbench build left hashed bundles in static/assets: only the redirect page stays
      rmSync(resolve(dir, 'assets'), { recursive: true, force: true });
      mkdirSync(dir, { recursive: true });
      writeFileSync(resolve(dir, 'index.html'), REDIRECT);
    },
  };
}

export default defineConfig({
  base: './',
  plugins: [singleFile()],
  cacheDir: PORT === 5173 ? 'node_modules/.vite' : `node_modules/.vite-${PORT}`,
  build: {
    outDir: resolve(OUT, 'viewer'),
    emptyOutDir: true,
    modulePreload: false,
    cssCodeSplit: false,
    assetsInlineLimit: Number.MAX_SAFE_INTEGER,
    chunkSizeWarningLimit: 2000, // everything is in one file by design
    reportCompressedSize: false,
  },
  server: {
    host: '127.0.0.1',
    port: PORT,
    strictPort: true,
    // `npm run dev`: the standalone viewer against a `topop serve` on :8000
    proxy: { '/api': { target: process.env.VITE_API_TARGET ?? 'http://127.0.0.1:8000', changeOrigin: true } },
  },
});
