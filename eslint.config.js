// ESLint for the no-build web UI (tqdaemon/static). Run: npm run lint (also in scripts/ci.ps1 -Mode full).
//
// Modules import their helpers. Only i18n (classic script) and `window.x = ...` flags/hooks are page-level,
// so `no-undef` flags any module that calls a helper by bare global name instead of importing it.
import fs from 'node:fs';
import path from 'node:path';
import js from '@eslint/js';
import globals from 'globals';

const STATIC = 'tqdaemon/static';

function pageGlobals() {
  const names = new Set(['i18n']);  // i18n.js (classic script) sets window.i18n before the modules load
  const walk = dir => fs.readdirSync(dir, { withFileTypes: true }).flatMap(e =>
    e.isDirectory() ? walk(path.join(dir, e.name)) : e.name.endsWith('.js') ? [path.join(dir, e.name)] : []);
  for (const file of walk(path.join(STATIC, 'js'))) {
    for (const m of fs.readFileSync(file, 'utf8').matchAll(/\bwindow\.([A-Za-z_$][\w$]*)\s*=/g)) names.add(m[1]);
  }
  return Object.fromEntries([...names].map(n => [n, 'readonly']));
}

const shared = {
  // Empty catch blocks are the house idiom for best-effort UI work (storage, clipboard, optional APIs).
  'no-empty': ['error', { allowEmptyCatch: true }],
  'no-unused-vars': ['error', { args: 'none', caughtErrors: 'none', varsIgnorePattern: '^_' }],
};

export default [
  { ignores: ['node_modules/**', '**/*.min.js'] },
  js.configs.recommended,
  {
    files: [`${STATIC}/js/**/*.js`],
    languageOptions: { ecmaVersion: 2024, sourceType: 'module', globals: { ...globals.browser, ...pageGlobals() } },
    rules: shared,
  },
  {
    files: [`${STATIC}/i18n.js`, `${STATIC}/theme-boot.js`],
    languageOptions: { ecmaVersion: 2024, sourceType: 'script', globals: globals.browser },
    rules: shared,
  },
  {
    files: [`${STATIC}/sw.js`],
    languageOptions: { ecmaVersion: 2024, sourceType: 'script', globals: globals.serviceworker },
    rules: shared,
  },
];
