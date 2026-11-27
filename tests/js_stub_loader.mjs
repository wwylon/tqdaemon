// Test-only module hook: lets Node tests replace a page function by assigning globalThis.name.
//
// UI modules import their helpers (no page globals in production). Tests stub behaviour by assigning
// globalThis.retryTask = ... and expect other modules to call the stub. For every imported name that a
// module only calls, this hook renames the import and adds a same-named function that calls
// globalThis[name] when it is a function (main.js puts the real export there), else the import.
// main.js itself is left alone: it is what fills globalThis.
export async function load(url, context, nextLoad) {
  const out = await nextLoad(url, context);
  if (!/\/static\/js\/.+\.js(\?|$)/.test(url) || /\/static\/js\/main\.js(\?|$)/.test(url)) return out;
  let src = String(out.source);
  const code = src.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/.*$/gm, '').replace(/'(?:\\.|[^'\\\n])*'/g, "''");
  const wraps = [];
  src = src.replace(/^import \{([^}]*)\} from ('[^']+');/gm, (all, names, from) => {
    const parts = names.split(',').map(s => s.trim()).filter(Boolean).map(spec => {
      const [real, local = real] = spec.split(/\s+as\s+/).map(s => s.trim());
      const uses = code.match(new RegExp(String.raw`(?<![\w.$])` + local.replace(/\$/g, '\\$') + String.raw`\b(?!\s*\()`, 'g')) || [];
      // the import line itself is one non-call use; anything else (passed as a value, constant) stays as is
      if (uses.length > 1 || !/^[a-z_]/i.test(local)) return spec;
      wraps.push(local);
      return `${real} as __tq_${local}`;
    });
    return `import { ${parts.join(', ')} } from ${from};`;
  });
  if (!wraps.length) return out;
  src += '\n' + wraps.map(n =>
    `function ${n}(...a) { const f = globalThis[${JSON.stringify(n)}]; return (typeof f === 'function' && f !== ${n} ? f : __tq_${n}).apply(this, a); }`
  ).join('\n') + '\n';
  return { ...out, source: src, shortCircuit: true };
}
