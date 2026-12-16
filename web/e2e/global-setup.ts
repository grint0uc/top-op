import { existsSync, readFileSync } from 'node:fs';
import { VIEWER_HTML } from './helpers';

// The e2e exercise the committed single-file build (what `topop mcp` and `topop serve` ship), not a dev server.
export default function globalSetup(): void {
  if (!existsSync(VIEWER_HTML) || !readFileSync(VIEWER_HTML, 'utf8').includes('data-testid="viewer"')) {
    throw new Error(`${VIEWER_HTML} is missing or not the viewer build: run \`make build\` first`);
  }
}
