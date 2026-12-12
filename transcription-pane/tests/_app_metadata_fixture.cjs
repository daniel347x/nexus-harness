// The App metadata fixture for the legacy browser-client tests: the REAL payload from transcription-pane/app_metadata.py,
// built once per test process, so a browser module is exercised against the server's own descriptors instead of a
// second hardcoded mirror in the tests. The consumer modules read it through globalThis.opcAppMetadata, exactly as the
// page's boot loader (static/app-metadata.js, GET /api/app/metadata) provides it.
const path = require('node:path');
const {execFileSync} = require('node:child_process');

const REPO = path.resolve(__dirname, '..', '..');
let cached = null;

// The actual metadata object the server builds (schema_version, commit and all twelve families), cached per process.
function getMetadata() {
  if (cached) return cached;
  const parts = [path.join(REPO, 'transcription-pane'), path.join(REPO, 'scripts')];
  if (process.env.PYTHONPATH) parts.push(process.env.PYTHONPATH);
  const script = 'import json, app_metadata; print(json.dumps(app_metadata.build_metadata()))';
  const output = execFileSync('python3', ['-c', script], {
    cwd: REPO,
    env: {...process.env, PYTHONPATH: parts.join(path.delimiter), PYTHONDONTWRITEBYTECODE: '1'},
    encoding: 'utf8',
    timeout: 60000,
  });
  cached = JSON.parse(output);
  return cached;
}

// The seam the page and the Node acceptance test use: get()/ready() plus the payload's own families as direct
// properties. Returns the payload so a test can read a declared value instead of repeating it.
function metadataApi() {
  const payload = getMetadata();
  return {get: () => payload, ready: async () => payload, ...payload};
}

function inject(target = globalThis) {
  const payload = getMetadata();
  target.opcAppMetadata = metadataApi();
  return payload;
}

module.exports = {getMetadata, metadataApi, inject};
