// Run with: node tests/layout.test.js   (no dependencies)
const layout = require('../mesamap/static/layout.js');
const assert = require('assert');

function box(id, rows) { return { id, w: 120 + (id.length * 4), h: 40 + rows * 16 }; }

// The Ecore metamodel from the reference diagram.
const INH = [['EAnnotation','EModelElement'],['ENamedElement','EModelElement'],['EFactory','EModelElement'],
  ['ETypedElement','ENamedElement'],['EClassifier','ENamedElement'],['EPackage','ENamedElement'],['EEnumLiteral','ENamedElement'],
  ['EOperation','ETypedElement'],['EParameter','ETypedElement'],['EStructuralFeature','ETypedElement'],
  ['EClass','EClassifier'],['EDataType','EClassifier'],['EEnum','EDataType'],['EReference','EStructuralFeature'],['EAttribute','EStructuralFeature']];
const ASSOC = [['EModelElement','EAnnotation'],['ETypedElement','EClassifier'],['EOperation','EParameter'],['EOperation','EClassifier'],
  ['EClass','EOperation'],['EClass','EStructuralFeature'],['EClass','EClass'],['EClass','EReference'],['EClass','EAttribute'],
  ['EPackage','EClassifier'],['EPackage','EPackage'],['EPackage','EFactory'],['EFactory','EPackage'],['EEnum','EEnumLiteral'],
  ['EReference','EReference'],['EReference','EClass'],['EAttribute','EDataType'],['EClass','EClass']];
const names = new Set(); INH.concat(ASSOC).forEach(p => p.forEach(n => names.add(n)));
const input = {
  nodes: [...names].sort().map(n => box(n, n.length % 5)),
  edges: INH.map((p, i) => ({ id: 'i' + i, kind: 'inherits', source: p[0], target: p[1] }))
    .concat(ASSOC.map((p, i) => ({ id: 'a' + i, kind: 'assoc', source: p[0], target: p[1] }))),
};

function check(name, input) {
  const t0 = Date.now(), r = layout(input), ms = Date.now() - t0;
  const ids = Object.keys(r.nodes);
  assert.strictEqual(ids.length, input.nodes.length, name + ': every node is placed');
  // 1. no overlapping boxes
  let overlaps = 0;
  for (let i = 0; i < ids.length; i++) for (let j = i + 1; j < ids.length; j++) {
    const a = r.nodes[ids[i]], b = r.nodes[ids[j]];
    if (a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y) overlaps++;
  }
  // 2. orthogonal edges, 3. ends on box borders, 4. no edge cuts through a foreign box
  let diagonal = 0, offBorder = 0, through = 0, missing = 0;
  const onBorder = (p, n) => {
    const eps = 0.6, inX = p.x >= n.x - eps && p.x <= n.x + n.w + eps, inY = p.y >= n.y - eps && p.y <= n.y + n.h + eps;
    return (inX && (Math.abs(p.y - n.y) < eps || Math.abs(p.y - n.y - n.h) < eps)) || (inY && (Math.abs(p.x - n.x) < eps || Math.abs(p.x - n.x - n.w) < eps));
  };
  input.edges.forEach(e => {
    const route = r.edges[e.id]; if (!route) { missing++; return; }
    const pts = route.points;
    for (let i = 0; i + 1 < pts.length; i++) {
      if (Math.abs(pts[i].x - pts[i + 1].x) > 0.01 && Math.abs(pts[i].y - pts[i + 1].y) > 0.01) diagonal++;
      ids.forEach(id => {
        if (id === e.source || id === e.target) return;
        const n = r.nodes[id], x1 = Math.min(pts[i].x, pts[i + 1].x), x2 = Math.max(pts[i].x, pts[i + 1].x), y1 = Math.min(pts[i].y, pts[i + 1].y), y2 = Math.max(pts[i].y, pts[i + 1].y);
        if (x2 > n.x + 0.5 && x1 < n.x + n.w - 0.5 && y2 > n.y + 0.5 && y1 < n.y + n.h - 0.5) through++;
      });
    }
    if (!onBorder(pts[0], r.nodes[e.source]) || !onBorder(pts[pts.length - 1], r.nodes[e.target])) offBorder++;
  });
  // 5. inheritance: parents above children
  let inverted = 0;
  input.edges.filter(e => e.kind === 'inherits').forEach(e => { if (r.nodes[e.target].y >= r.nodes[e.source].y) inverted++; });
  console.log(`${name.padEnd(22)} nodes=${ids.length} size=${Math.round(r.width)}x${Math.round(r.height)} ${ms}ms | overlaps=${overlaps} diagonal=${diagonal} offBorder=${offBorder} through=${through} missing=${missing} inverted=${inverted}`);
  assert.deepStrictEqual([overlaps, diagonal, offBorder, through, missing, inverted], [0, 0, 0, 0, 0, 0], name);
  return r;
}

check('ecore metamodel', input);
check('inheritance only', { nodes: input.nodes, edges: input.edges.filter(e => e.kind === 'inherits') });
check('no inheritance', { nodes: ['EClass','EOperation','EParameter','EAttribute','EDataType'].map(n => box(n, 2)), edges: [['EClass','EOperation'],['EClass','EAttribute'],['EOperation','EParameter'],['EAttribute','EDataType'],['EDataType','EClass']].map((p, i) => ({ id: 'x' + i, kind: 'assoc', source: p[0], target: p[1] })) });
check('isolated + pair', { nodes: [box('A', 2), box('B', 3), box('C', 1), box('D', 0)], edges: [{ id: 'e', kind: 'assoc', source: 'A', target: 'B' }] });
check('single node', { nodes: [box('A', 2)], edges: [] });
check('parallel assocs', { nodes: [box('A', 2), box('B', 3)], edges: [1, 2, 3].map(i => ({ id: 'p' + i, kind: 'assoc', source: 'A', target: 'B' })) });
// a 40-class random-ish model for speed and robustness
const big = { nodes: [], edges: [] };
for (let i = 0; i < 40; i++) big.nodes.push(box('C' + String(i).padStart(2, '0'), i % 6));
for (let i = 1; i < 40; i++) big.edges.push({ id: 'bi' + i, kind: 'inherits', source: 'C' + String(i).padStart(2, '0'), target: 'C' + String(Math.floor(i / 3)).padStart(2, '0') });
for (let i = 0; i < 30; i++) big.edges.push({ id: 'ba' + i, kind: 'assoc', source: 'C' + String((i * 7) % 40).padStart(2, '0'), target: 'C' + String((i * 11 + 3) % 40).padStart(2, '0') });
big.edges = big.edges.filter(e => e.source !== e.target || e.kind === 'assoc');
check('40 classes', big);
console.log('layout: all checks passed');
