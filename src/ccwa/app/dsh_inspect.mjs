// feature_ids: CON-01, TOOL-06, NFR-05, NFR-07
// Version-gated, read-only composition. Never call loadProfile/prepareProfile/boot.
import {createRequire} from 'node:module';
import {pathToFileURL} from 'node:url';
import {readFileSync, statSync} from 'node:fs';
import {dirname, join, resolve} from 'node:path';

try {
  const [anchor, profile, home] = process.argv.slice(2);
  if (!/^[A-Za-z0-9_-]{1,80}$/.test(profile) || profile.toLowerCase() === 'desktop') throw Error();
  const require = createRequire(anchor);
  const boot = await import(pathToFileURL(require.resolve('@deepseek-ai/dsh-app-boot')).href);
  boot.loadLayeredEnv('dsh', process.cwd(), () => { throw Error(); });
  const loaded = boot.loadProfileDirectory('dsh', join(home, 'profiles', profile), anchor);
  const rows = boot.composeEntries([
    loaded.layers.flatMap(layer => layer.patches), loaded.patches,
    boot.loadOptionalPatches('dsh', join(home, 'cordis.patch.yml')) ?? []
  ]);
  const relevant = new Set(['@deepseek-ai/dsh-llm-deepseek', '@deepseek-ai/dsh-llm-pi-ai',
    '@deepseek-ai/dsh-web-search-deepseek', '@deepseek-ai/dsh-settings-file']);
  const check = value => {
    if (value && typeof value === 'object') {
      if ('__jsExpr' in value) throw Error();
      for (const item of Object.values(value)) check(item);
    }
  };
  for (const row of rows) if (relevant.has(row.name)) check(row);
  const providers = rows.filter(row => row.name === '@deepseek-ai/dsh-settings-file' && row.disabled !== true);
  if (providers.length !== 1) throw Error();
  const value = providers[0].config ?? {};
  const path = value.path ? resolve(value.path) : join(value.dshHome ?? home, 'settings.yaml');
  let settings = {};
  try {
    if (statSync(path).size > 1048576) throw Error();
    const source = readFileSync(path, 'utf8');
    const yaml = require('js-yaml');
    settings = yaml.load(source, {schema: yaml.JSON_SCHEMA}) ?? {};
  } catch (error) { if (error.code !== 'ENOENT') throw error; }
  if (!settings || typeof settings !== 'object' || Array.isArray(settings)) throw Error();
  const names = new Set(Object.keys(settings['llm-pi-ai']?.providers ?? {}));
  for (const row of rows) if (row.name === '@deepseek-ai/dsh-llm-pi-ai' && row.disabled !== true)
    for (const name of Object.keys(row.config?.providers ?? {})) names.add(name);
  const pi_catalog = {};
  if (names.size) {
    // pi-ai 0.85.1 exports this entry for ESM import only, not require.resolve.
    // The containing dependency and version were verified before this helper.
    const catalog = await import(pathToFileURL(join(dirname(anchor), 'node_modules/@earendil-works/pi-ai/dist/providers/all.js')).href);
    const providers = new Map(catalog.builtinProviders().map(provider => [provider.id, provider]));
    for (const name of names) if (providers.has(name)) pi_catalog[name] = {
      baseURL: providers.get(name).baseUrl,
      models: catalog.getBuiltinModels(name).map(model => ({id: model.id, api: model.api, baseURL: model.baseUrl}))
    };
  }
  process.stdout.write(JSON.stringify({config: {entries: rows, settings, profile, pi_catalog}, environment: process.env}));
} catch {
  // Never print config, secrets, package error text, or user paths.
  process.stderr.write('client_config_invalid\n');
  process.exitCode = 1;
}
