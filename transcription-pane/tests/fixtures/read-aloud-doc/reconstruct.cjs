'use strict';
// Reconstruct the stripped structural fixtures in this folder (format: opc-read-aloud-doc-fixture/1).
// The fixtures carry structure, lengths and sentence/word boundaries only; the prose is generic filler.
// See README.md for the format. Keep this decoder in step with generate.py's reference decoder.

const fs = require('node:fs');
const path = require('node:path');

const FILES = {
  'master-spec-subtree': 'master-spec.json',
  'manager-sessions-instructions': 'manager-sessions-instructions.json',
  'manager-app-dock': 'manager-app-dock.json',
  categorization: 'categorization.json',
  skyview: 'skyview.json',
};

const WORD = [
  'lorem', 'ipsum', 'dolor', 'sit', 'amet', 'consectetur', 'adipiscing', 'elit', 'sed',
  'eiusmod', 'tempor', 'incididunt', 'labore', 'dolore', 'magna', 'aliqua', 'enim',
  'minim', 'veniam', 'quis', 'nostrud', 'exercitation', 'ullamco', 'laboris', 'aliquip',
  'commodo', 'consequat', 'adipisci', 'numquam', 'eius', 'modi', 'tempora', 'incidunt',
];
const ALPHA = 'abcdefghijklmnopqrstuvwxyz';

function fillerWord(n, i) {
  if (n <= 0) return '';
  const w = WORD[i % WORD.length];
  return (w.repeat(Math.floor(n / w.length) + 1)).slice(0, n);
}

function fillerLetters(n, i) {
  if (n <= 0) return '';
  const start = (i * 7) % ALPHA.length;
  let out = '';
  for (let k = 0; k < n; k += 1) out += ALPHA[(start + k) % ALPHA.length];
  return out;
}

function headingText(num, n) {
  let base = `Heading ${num}`;
  if (base.length > n) base = `H${num}`;
  if (base.length > n) base = base.slice(0, n);
  let out = base;
  let k = 0;
  while (out.length < n) {
    const room = n - out.length;
    if (room === 1) {
      out += 'x';
      break;
    }
    out += ' ' + fillerWord(Math.min(room - 1, 12), k);
    k += 1;
  }
  return out;
}

// "<words><tail punctuation>" per segment; word counts are decimal, tails are never digits.
function parseSpec(spec) {
  const out = [];
  const rx = /(\d+)([^\d]*)/g;
  let m;
  while ((m = rx.exec(spec)) !== null) out.push([Number(m[1]), m[2]]);
  return out;
}

function textBody(n, spec) {
  const segs = parseSpec(spec);
  const wc = segs.reduce((sum, [w]) => sum + w, 0);
  if (wc === 0) return segs.map(([, tail]) => tail).join('');
  const punct = segs.reduce((sum, [, tail]) => sum + tail.length, 0);
  const tokenCount = wc + segs.filter(([w, tail]) => w === 0 && tail).length;
  const letters = Math.max(0, n - punct - (tokenCount - 1));
  const base = Math.floor(letters / wc);
  const rem = letters % wc;
  const lens = [];
  for (let i = 0; i < wc; i += 1) lens.push(i < rem ? base + 1 : base);
  const out = [];
  let idx = 0;
  for (const [w, tail] of segs) {
    if (w === 0) {
      if (tail) out.push(tail);
      continue;
    }
    for (let k = 0; k < w; k += 1) {
      const word = fillerWord(lens[idx], idx) + (k === w - 1 ? tail : '');
      idx += 1;
      out.push(word);
    }
  }
  return out.join(' ');
}

function reconstruct(recipe) {
  if (!recipe || recipe.format !== 'opc-read-aloud-doc-fixture/1') {
    throw new Error('not an opc-read-aloud-doc-fixture/1 recipe');
  }
  const prefixes = recipe.prefixes;
  const out = [];
  let heads = 0;
  for (const rec of recipe.lines) {
    if (rec === 0) {
      out.push('');
      continue;
    }
    const t = rec[0];
    if (t === 1) {
      out.push(prefixes[rec[1]] + textBody(rec[2], rec[3]));
    } else if (t === 2) {
      const cells = rec[2].map((len, i) => fillerLetters(len, i)).join('|');
      out.push(prefixes[rec[1]] + '|' + cells + '|');
    } else if (t === 3 || t === 4 || t === 5 || t === 7) {
      out.push(rec[1]);
    } else if (t === 6) {
      heads += 1;
      out.push(prefixes[rec[1]] + headingText(heads, rec[2]));
    } else {
      throw new Error(`bad fixture line record: ${JSON.stringify(rec)}`);
    }
  }
  return out.join('\n') + (recipe.trailing_newline ? '\n' : '');
}

function load(name) {
  const file = FILES[name] || name;
  const full = path.join(__dirname, file.endsWith('.json') ? file : `${file}.json`);
  return JSON.parse(fs.readFileSync(full, 'utf8'));
}

function loadText(name) {
  return reconstruct(load(name));
}

module.exports = { FILES, load, loadText, reconstruct };
