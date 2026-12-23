// Search text folding shared by the MCP worker and scripts/mcp_index.py.
// Both sides must produce identical output; tests/helpers/search-fold-cases.json
// pins the behaviour for JavaScript and Python.
export const INDEX_FORMAT = 2;

const GREEK = {
  alpha: 'α', beta: 'β', gamma: 'γ', delta: 'δ', epsilon: 'ε', varepsilon: 'ε', zeta: 'ζ', eta: 'η',
  theta: 'θ', vartheta: 'θ', iota: 'ι', kappa: 'κ', lambda: 'λ', mu: 'μ', nu: 'ν', xi: 'ξ', pi: 'π',
  varpi: 'ϖ', rho: 'ρ', varrho: 'ρ', sigma: 'σ', varsigma: 'σ', tau: 'τ', upsilon: 'υ', phi: 'φ',
  varphi: 'φ', chi: 'χ', psi: 'ψ', omega: 'ω', infty: '∞', partial: '∂', nabla: '∇', cdot: '·',
  times: '×', pm: '±', approx: '≈', neq: '≠', ne: '≠', leq: '≤', le: '≤', geq: '≥', ge: '≥', to: '→',
  rightarrow: '→', propto: '∝', degree: '°', circ: '°',
};
// Layout-only commands carry no searchable meaning.
const SILENT = new Set(['left', 'right', 'mathrm', 'mathbf', 'mathit', 'mathcal', 'boldsymbol', 'text', 'textbf',
  'rm', 'bf', 'it', 'displaystyle', 'quad', 'qquad', 'big', 'bigg', 'bigl', 'bigr', 'biggl', 'biggr', 'limits', 'operatorname']);
const DROP = new Set(['$', '{', '}']);
// The same explicit set as SPACE in scripts/mcp_index.py (JavaScript's \s).
const SPACES = new Set(['\t', '\n', '\v', '\f', '\r', ' ', '\u00a0', '\u1680', '\u2028', '\u2029', '\u202f', '\u205f', '\u3000', '\ufeff',
  ...Array.from({ length: 11 }, (_, i) => String.fromCharCode(0x2000 + i))]);
const isSpace = ch => SPACES.has(ch);
const isLetter = ch => ch >= 'a' && ch <= 'z';

// Returns the folded text and, for every UTF-16 unit of it, the offset of the
// original character it came from, so hits can be mapped back to Markdown.
export function foldWithMap(value) {
  const chars = [], origin = [];
  let offset = 0;
  for (const raw of String(value)) {
    const piece = raw === '\0' ? '\uFFFD' : raw.normalize('NFKC').toLowerCase();
    for (const ch of piece) { chars.push(ch); origin.push(offset); }
    offset += raw.length;
  }
  let text = '';
  const map = [];
  for (let i = 0; i < chars.length; i++) {
    const ch = chars[i];
    if (ch === '\\') {
      let j = i + 1;
      while (j < chars.length && isLetter(chars[j])) j++;
      if (j > i + 1) {
        const name = chars.slice(i + 1, j).join('');
        const out = GREEK[name] ?? (SILENT.has(name) ? '' : name);
        for (const o of out) { text += o; map.push(origin[i]); }
        i = j - 1;
      } else if (',;:!'.includes(chars[i + 1] ?? 'x')) i++; // LaTeX spacing such as \,
      continue;
    }
    if (isSpace(ch) || DROP.has(ch)) continue;
    text += ch;
    for (let k = 0; k < ch.length; k++) map.push(origin[i]);
  }
  return { text, map };
}

export const fold = value => foldWithMap(value).text;
