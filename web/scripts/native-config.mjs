// Bakes the live runtime config into the native (Capacitor) bundle.
//
// On the web, config.js is rewritten at container startup (see
// docker-entrypoint.d/40-inject-config.sh) with the real API URL and
// Firebase config. The iOS app has no container: it ships whatever
// dist/config.js the build produced, which is the local-dev no-op from
// public/config.js. Without this step an Xcode build points at
// http://localhost:8000 and has no Firebase config, so it can't reach the
// backend at all. This copies the deployed config.js (public values only:
// the API URL and Firebase web config, both already served to every
// browser) into dist/ before `cap sync` copies dist/ into the iOS project.
//
// NATIVE_CONFIG_URL overrides the source, e.g. to point a test build at a
// staging deploy.
import { writeFile } from 'node:fs/promises';

const url = process.env.NATIVE_CONFIG_URL || 'https://app.traveldiscoveries.app/config.js';

const res = await fetch(url);
if (!res.ok) {
  console.error(`native-config: ${url} -> HTTP ${res.status}`);
  process.exit(1);
}
const body = await res.text();

// Refuse to ship a config that would leave the app unable to reach its
// backend or sign anyone in (an empty value means the deploy didn't set it).
const apiUrl = body.match(/__API_URL__\s*=\s*"([^"]*)"/)?.[1];
const apiKey = body.match(/apiKey:\s*"([^"]*)"/)?.[1];
const projectId = body.match(/projectId:\s*"([^"]*)"/)?.[1];
if (!apiUrl?.startsWith('https://') || !apiKey || !projectId) {
  console.error(`native-config: ${url} is missing the API URL or Firebase config; not writing it.`);
  process.exit(1);
}

await writeFile(new URL('../dist/config.js', import.meta.url), body);
console.log(`native-config: dist/config.js from ${url} (API ${apiUrl})`);
