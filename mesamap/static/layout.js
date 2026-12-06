/* mesamap layout engine: layered ("Sugiyama") placement of UML class boxes with orthogonal edge routing.
 *
 *   layout({ nodes: [{id, w, h}], edges: [{id, kind, source, target, weight?}] }, opts)
 *     -> { nodes: {id: {x, y, w, h}}, edges: {id: {points: [{x, y}, ...]}}, width, height }
 *
 * Edge kinds: "inherits" (source = child, target = parent; parents are placed above children),
 *             "assoc" and "dep" (source -> target; placed by their direction only when a node has no
 *             inheritance relation).  Edge points run from source to target and are strictly
 *             horizontal/vertical.  Inheritance edges of one parent share a stem and a bus, so they
 *             draw as one merged line, as in the classic UML class diagram.
 *
 * Steps: connected components -> layers -> dummy nodes for long edges -> barycenter crossing
 * reduction -> x coordinates by isotonic regression (keeps order and minimum separation) -> track
 * assignment per channel between layers -> orthogonal polylines.  Pure functions, no DOM.
 */
(function (root) {
  'use strict';

  const DEFAULTS = {
    nodeGap: 56,     // minimum horizontal space between two boxes
    dummyGap: 18,    // ... between a box and a passing edge, or two passing edges
    trackGap: 11,    // vertical distance between parallel horizontal edge runs
    chanPad: 34,     // room under a box / above a box for labels and arrow heads
    minChan: 60,     // minimum height between two layers
    sideGap: 90,     // extra space between boxes joined by a same-layer edge
    loopW: 34,       // room reserved to the right of a box with a self association
    compGap: 80,     // space between disconnected diagrams
    sweeps: 24,
  };

  const push = (m, k, v) => { let a = m.get(k); if (!a) m.set(k, a = []); a.push(v); };

  // Isotonic regression (pool adjacent violators): the non-decreasing sequence closest to d (weights w).
  function pav(d, w) {
    const blocks = [];
    for (let i = 0; i < d.length; i++) {
      blocks.push({ sum: d[i] * w[i], wt: w[i], n: 1 });
      while (blocks.length > 1) {
        const b = blocks[blocks.length - 1], a = blocks[blocks.length - 2];
        if (a.sum / a.wt > b.sum / b.wt) { a.sum += b.sum; a.wt += b.wt; a.n += b.n; blocks.pop(); } else break;
      }
    }
    const out = [];
    blocks.forEach(b => { const m = b.sum / b.wt; for (let k = 0; k < b.n; k++) out.push(m); });
    return out;
  }

  function simplify(pts) {
    const out = [];
    pts.forEach(p => { const l = out[out.length - 1]; if (!l || Math.abs(l.x - p.x) > 0.01 || Math.abs(l.y - p.y) > 0.01) out.push({ x: p.x, y: p.y }); });
    for (let i = 1; i + 1 < out.length;) {
      const a = out[i - 1], b = out[i], c = out[i + 1];
      if ((Math.abs(a.x - b.x) < 0.01 && Math.abs(b.x - c.x) < 0.01) || (Math.abs(a.y - b.y) < 0.01 && Math.abs(b.y - c.y) < 0.01)) out.splice(i, 1); else i++;
    }
    return out;
  }

  function components(nodes, edges) {
    const parent = new Map(nodes.map(n => [n.id, n.id]));
    const find = x => { while (parent.get(x) !== x) { parent.set(x, parent.get(parent.get(x))); x = parent.get(x); } return x; };
    edges.forEach(e => { const a = find(e.source), b = find(e.target); if (a !== b) parent.set(a, b); });
    const groups = new Map();
    nodes.forEach(n => push(groups, find(n.id), n));
    return [...groups.values()];
  }

  // Inheritance decides the layers; nodes without any inheritance relation are placed next to their neighbours.
  function assignLayers(nodes, edges) {
    const parentsOf = new Map(), inInh = new Set(), layer = new Map(), state = new Map();
    edges.forEach(e => { if (e.kind === 'inherits') { push(parentsOf, e.source, e.target); inInh.add(e.source); inInh.add(e.target); } });
    const depth = id => {
      if (layer.has(id)) return layer.get(id);
      if (state.get(id) === 1) return 0;            // cycle guard
      state.set(id, 1);
      let d = 0;
      (parentsOf.get(id) || []).forEach(p => { d = Math.max(d, depth(p) + 1); });
      state.set(id, 2); layer.set(id, d); return d;
    };
    nodes.forEach(n => { if (inInh.has(n.id)) depth(n.id); });

    const nbrs = new Map();
    edges.forEach(e => {
      if (e.kind === 'inherits') return;
      push(nbrs, e.source, { o: e.target, d: 1 });
      push(nbrs, e.target, { o: e.source, d: -1 });
    });
    let queue = nodes.filter(n => layer.has(n.id)).map(n => n.id);
    if (!queue.length) {   // no inheritance at all: the node that mostly owns others goes first
      const score = id => (nbrs.get(id) || []).reduce((t, n) => t + n.d, 0);
      const seed = nodes.slice().sort((a, b) => score(b.id) - score(a.id))[0];
      layer.set(seed.id, 0); queue = [seed.id];
    }
    let qi = 0;
    for (;;) {
      while (qi < queue.length) {
        const id = queue[qi++], L = layer.get(id);
        (nbrs.get(id) || []).forEach(n => { if (!layer.has(n.o)) { layer.set(n.o, L + n.d); queue.push(n.o); } });
      }
      const rest = nodes.find(n => !layer.has(n.id));
      if (!rest) break;
      layer.set(rest.id, 0); queue.push(rest.id);
    }
    const used = [...new Set(layer.values())].sort((a, b) => a - b), remap = new Map(used.map((v, i) => [v, i]));
    layer.forEach((v, k) => layer.set(k, remap.get(v)));
    return layer;
  }

  function layoutComponent(nodes, edges, o) {
    const real = new Map(nodes.map((n, i) => [n.id, { id: n.id, w: n.w, h: n.h, rightExtra: n.self ? o.loopW : 0, dummy: false, idx: i, selfEdges: n.selfEdges || [] }]));
    const layerOf = assignLayers(nodes, edges);
    real.forEach(n => { n.layer = layerOf.get(n.id); });
    const all = new Map(real), chains = [], same = [];

    edges.forEach(e => {
      const la = real.get(e.source).layer, lb = real.get(e.target).layer;
      if (la === lb) { same.push(e); return; }
      const topId = la < lb ? e.source : e.target, botId = la < lb ? e.target : e.source, ids = [topId];
      for (let l = Math.min(la, lb) + 1; l < Math.max(la, lb); l++) {
        const id = `~${e.id}~${l}`; all.set(id, { id, w: 8, h: 0, dummy: true, layer: l, rightExtra: 0 }); ids.push(id);
      }
      ids.push(botId);
      chains.push({ e, ids, rev: topId !== e.source, segs: [] });
    });
    const L = Math.max(...[...all.values()].map(n => n.layer)) + 1;
    const ew = e => e.kind === 'inherits' ? 2 : e.kind === 'assoc' ? 1.5 : 0.5;
    const down = new Map(), up = new Map();
    chains.forEach(c => {
      for (let i = 0; i + 1 < c.ids.length; i++) {
        const a = c.ids[i], b = c.ids[i + 1], w = ew(c.e) * ((all.get(a).dummy || all.get(b).dummy) ? 3 : 1);
        push(down, a, { id: b, w }); push(up, b, { id: a, w });
      }
    });

    // ---- ordering inside layers
    const layers = Array.from({ length: L }, () => []), seen = new Set();
    const visit = id => { if (seen.has(id)) return; seen.add(id); layers[all.get(id).layer].push(id); (down.get(id) || []).forEach(n => visit(n.id)); };
    [...all.values()].filter(n => !n.dummy).sort((a, b) => a.layer - b.layer || a.idx - b.idx).forEach(n => visit(n.id));
    const pos = new Map();
    const reindex = () => layers.forEach(l => l.forEach((id, i) => pos.set(id, i)));
    reindex();
    const crossings = () => {
      let c = 0;
      for (let li = 0; li + 1 < L; li++) {
        const es = [];
        layers[li].forEach(u => (down.get(u) || []).forEach(n => es.push([pos.get(u), pos.get(n.id), n.w])));
        for (let i = 0; i < es.length; i++) for (let j = i + 1; j < es.length; j++) {
          const a = es[i], b = es[j];
          if ((a[0] - b[0]) * (a[1] - b[1]) < 0) c += a[2] * b[2];
        }
      }
      return c;
    };
    let best = layers.map(l => l.slice()), bestC = crossings();
    for (let it = 0; it < o.sweeps && bestC > 0; it++) {
      const dir = it % 2 === 0 ? 1 : -1, nb = dir > 0 ? up : down, order = [];
      if (dir > 0) for (let li = 1; li < L; li++) order.push(li); else for (let li = L - 2; li >= 0; li--) order.push(li);
      order.forEach(li => {
        const keyed = layers[li].map((id, i) => {
          let s = 0, wt = 0; (nb.get(id) || []).forEach(n => { s += pos.get(n.id) * n.w; wt += n.w; });
          return { id, i, b: wt ? s / wt : i };
        });
        keyed.sort((a, b) => a.b - b.b || a.i - b.i);
        layers[li] = keyed.map(k => k.id); layers[li].forEach((id, i) => pos.set(id, i));
      });
      const c = crossings();
      if (c < bestC) { bestC = c; best = layers.map(l => l.slice()); }
    }
    best.forEach((l, i) => { layers[i] = l; }); reindex();

    // pull the two ends of a same-layer edge next to each other when that adds no crossings
    same.forEach(e => {
      const la = layers[all.get(e.source).layer];
      let ia = la.indexOf(e.source), ib = la.indexOf(e.target);
      if (Math.abs(ia - ib) <= 1) return;
      const before = crossings(), snapshot = la.slice();
      la.splice(ib, 1); ia = la.indexOf(e.source); la.splice(ia + 1, 0, e.target); reindex();
      if (crossings() > before) { la.splice(0, la.length, ...snapshot); reindex(); }
    });
    const adjacent = e => { const a = pos.get(e.source), b = pos.get(e.target); return all.get(e.source).layer === all.get(e.target).layer && Math.abs(a - b) === 1; };
    const pairCnt = new Map();
    same.forEach(e => { if (adjacent(e)) { pairCnt.set(e.source + '|' + e.target, (pairCnt.get(e.source + '|' + e.target) || 0) + 1); pairCnt.set(e.target + '|' + e.source, (pairCnt.get(e.target + '|' + e.source) || 0) + 1); } });

    // ---- x coordinates
    const sep = (a, b) => {
      const k = pairCnt.get(a.id + '|' + b.id);
      return (a.w + b.w) / 2 + ((a.dummy || b.dummy) ? o.dummyGap : o.nodeGap) + a.rightExtra + (k ? o.sideGap + 40 * (k - 1) : 0);
    };
    const X = new Map();
    layers.forEach(l => { let x = 0; l.forEach((id, i) => { if (i) x += sep(all.get(l[i - 1]), all.get(id)); X.set(id, x); }); });
    const placeLayer = (li, dir) => {
      const arr = layers[li]; if (!arr.length) return;
      const off = [0]; for (let i = 1; i < arr.length; i++) off.push(off[i - 1] + sep(all.get(arr[i - 1]), all.get(arr[i])));
      const d = [], w = [];
      arr.forEach((id, i) => {
        const ns = dir > 0 ? up.get(id) : dir < 0 ? down.get(id) : (up.get(id) || []).concat(down.get(id) || []);
        let s = 0, wt = 0; (ns || []).forEach(n => { s += X.get(n.id) * n.w; wt += n.w; });
        d.push((wt ? s / wt : X.get(id)) - off[i]); w.push(wt ? 1 : 0.2);
      });
      const y = pav(d, w); arr.forEach((id, i) => X.set(id, y[i] + off[i]));
    };
    for (let it = 0; it < 12; it++) {
      for (let li = 1; li < L; li++) placeLayer(li, 1);
      for (let li = L - 2; li >= 0; li--) placeLayer(li, -1);
    }
    for (let li = 0; li < L; li++) placeLayer(li, 0);
    let minLeft = Infinity, maxRight = -Infinity;
    all.forEach(n => { minLeft = Math.min(minLeft, X.get(n.id) - n.w / 2); maxRight = Math.max(maxRight, X.get(n.id) + n.w / 2 + n.rightExtra); });
    all.forEach(n => X.set(n.id, X.get(n.id) - minLeft));
    const width = maxRight - minLeft;

    // ---- ports: edges leaving one side of a box are spread over it, ordered by where they go.
    const groups = new Map();
    const addGroup = (nodeId, side, key, otherX) => {
      const k = nodeId + '|' + side; let m = groups.get(k); if (!m) groups.set(k, m = new Map());
      const g = m.get(key); if (g) { g.sum += otherX; g.n++; } else m.set(key, { key, sum: otherX, n: 1 });
    };
    const keyTop = (c, firstId) => c.e.kind === 'inherits' ? 'inh:' + firstId : c.e.id;
    const keyBot = (c, lastId, firstId) => c.e.kind === 'inherits' ? 'inhin:' + lastId + ':' + firstId : c.e.id;
    chains.forEach(c => {
      const f = c.ids[0], l = c.ids[c.ids.length - 1];
      addGroup(f, 'b', keyTop(c, f), X.get(c.ids[1]));
      addGroup(l, 't', keyBot(c, l, f), X.get(c.ids[c.ids.length - 2]));
    });
    same.forEach(e => { if (!adjacent(e)) { addGroup(e.source, 't', e.id, X.get(e.target)); addGroup(e.target, 't', e.id, X.get(e.source)); } });
    const portCache = new Map();
    const portX = (nodeId, side, key) => {
      const n = all.get(nodeId); if (n.dummy) return X.get(nodeId);
      const ck = nodeId + '|' + side + '|' + key; if (portCache.has(ck)) return portCache.get(ck);
      const arr = [...groups.get(nodeId + '|' + side).values()].sort((a, b) => a.sum / a.n - b.sum / b.n || (a.key < b.key ? -1 : 1));
      const i = arr.findIndex(g => g.key === key), x = X.get(nodeId) - n.w / 2 + n.w * (i + 1) / (arr.length + 1);
      portCache.set(ck, x); return x;
    };

    // ---- channels: horizontal runs between layers; channel ci lies above layer ci
    const chan = Array.from({ length: L + 1 }, () => ({ nets: [], T: 0 })), netMap = new Map();
    chains.forEach(c => {
      for (let j = 0; j + 1 < c.ids.length; j++) {
        const a = all.get(c.ids[j]), b = all.get(c.ids[j + 1]), ci = a.layer + 1;
        const key = (j === 0 && c.e.kind === 'inherits') ? 'inh:' + a.id : c.e.id + ':' + j;
        const xin = portX(a.id, 'b', j === 0 ? keyTop(c, a.id) : null);
        const xout = portX(b.id, 't', j + 1 === c.ids.length - 1 ? keyBot(c, b.id, c.ids[0]) : null);
        let net = netMap.get(ci + '|' + key);
        if (!net) { net = { key, ci, xin, outs: [], track: -1 }; netMap.set(ci + '|' + key, net); chan[ci].nets.push(net); }
        net.outs.push(xout); c.segs.push({ net, xin, xout });
      }
    });
    same.forEach(e => {
      if (adjacent(e)) return;
      const ci = all.get(e.source).layer;
      e.arc = { key: e.id, ci, xin: portX(e.source, 't', e.id), outs: [portX(e.target, 't', e.id)], arc: true, track: -1 };
      chan[ci].nets.push(e.arc);
    });
    chan.forEach(ch => {
      const withH = ch.nets.filter(n => { n.lo = Math.min(n.xin, ...n.outs); n.hi = Math.max(n.xin, ...n.outs); return n.hi - n.lo > 0.5; });
      withH.sort((a, b) => a.lo - b.lo || a.hi - b.hi);
      const ends = [];
      withH.forEach(n => { let t = ends.findIndex(end => end + 10 < n.lo); if (t < 0) { t = ends.length; ends.push(0); } ends[t] = n.hi; n.track = t; });
      ch.T = ends.length;
    });
    const chH = chan.map((ch, ci) => ch.T ? 2 * o.chanPad + (ch.T - 1) * o.trackGap : (ci === 0 || ci === L ? 0 : o.minChan));
    const layerH = Array(L).fill(0);
    real.forEach(n => { layerH[n.layer] = Math.max(layerH[n.layer], n.h); });
    const layerTop = []; let yy = chH[0];
    for (let k = 0; k < L; k++) { layerTop[k] = yy; yy += layerH[k] + chH[k + 1]; }
    const height = yy;
    const chanTop = ci => ci === 0 ? 0 : layerTop[ci - 1] + layerH[ci - 1];
    const trackY = net => chanTop(net.ci) + o.chanPad + net.track * o.trackGap;

    // ---- geometry out
    const outNodes = new Map(), outEdges = new Map();
    real.forEach(n => outNodes.set(n.id, { x: X.get(n.id) - n.w / 2, y: layerTop[n.layer], w: n.w, h: n.h }));
    chains.forEach(c => {
      const pts = [];
      c.segs.forEach((s, j) => {
        const a = all.get(c.ids[j]), b = all.get(c.ids[j + 1]);
        const ya = a.dummy ? layerTop[a.layer] + layerH[a.layer] : layerTop[a.layer] + a.h, yb = layerTop[b.layer];
        pts.push({ x: s.xin, y: ya });
        if (s.net.track >= 0 && Math.abs(s.xin - s.xout) > 0.5) { const ty = trackY(s.net); pts.push({ x: s.xin, y: ty }, { x: s.xout, y: ty }); }
        pts.push({ x: s.net.track >= 0 ? s.xout : s.xin, y: yb });
      });
      outEdges.set(c.e.id, { points: simplify(c.rev ? pts.reverse() : pts) });
    });
    const sameIdx = new Map();
    same.forEach(e => {
      const a = real.get(e.source), b = real.get(e.target);
      if (e.arc) {
        const ty = trackY(e.arc), y0 = layerTop[a.layer];
        outEdges.set(e.id, { points: simplify([{ x: e.arc.xin, y: y0 }, { x: e.arc.xin, y: ty }, { x: e.arc.outs[0], y: ty }, { x: e.arc.outs[0], y: y0 }]) });
        return;
      }
      const left = X.get(a.id) < X.get(b.id) ? a : b, right = left === a ? b : a, key = left.id + '|' + right.id;
      const i = sameIdx.get(key) || 0; sameIdx.set(key, i + 1);
      const y = layerTop[a.layer] + Math.min(30 + i * 14, Math.min(a.h, b.h) - 12);
      const pts = [{ x: X.get(left.id) + left.w / 2, y }, { x: X.get(right.id) - right.w / 2, y }];
      outEdges.set(e.id, { points: left === a ? pts : pts.reverse() });
    });
    // self associations: a small loop on the right side of the box
    real.forEach(n => {
      n.selfEdges.forEach((e, i) => {
        const r = X.get(n.id) + n.w / 2, top = layerTop[n.layer], y1 = top + Math.min(22 + i * 26, Math.max(10, n.h - 34));
        outEdges.set(e.id, { points: [{ x: r, y: y1 }, { x: r + 24, y: y1 }, { x: r + 24, y: y1 + 16 }, { x: r, y: y1 + 16 }] });
      });
    });
    return { nodes: outNodes, edges: outEdges, width, height, count: nodes.length };
  }

  function layout(input, userOpts) {
    const o = Object.assign({}, DEFAULTS, userOpts || {});
    const ids = new Set(input.nodes.map(n => n.id));
    const nodes = input.nodes.map(n => ({ id: n.id, w: n.w, h: n.h, self: false, selfEdges: [] }));
    const byId = new Map(nodes.map(n => [n.id, n]));
    const plain = [];
    input.edges.forEach(e => {
      if (!ids.has(e.source) || !ids.has(e.target)) return;
      if (e.source === e.target) { const n = byId.get(e.source); n.self = true; n.selfEdges.push(e); } else plain.push(e);
    });
    const comps = components(nodes, plain).map(ns => {
      const set = new Set(ns.map(n => n.id));
      return layoutComponent(ns, plain.filter(e => set.has(e.source) && set.has(e.target)), o);
    });
    const multi = comps.filter(c => c.count > 1).sort((a, b) => b.count - a.count), singles = comps.filter(c => c.count === 1);
    const outNodes = {}, outEdges = {};
    const area = c => (c.width + o.compGap) * (c.height + o.compGap);
    const totalArea = comps.reduce((t, c) => t + area(c), 0);
    const targetW = Math.max(...comps.map(c => c.width), Math.sqrt(totalArea * 1.6));
    let x = 0, y = 0, rowH = 0, maxX = 0;
    const put = c => {
      if (x > 0 && x + c.width > targetW) { y += rowH + o.compGap; x = 0; rowH = 0; }
      c.nodes.forEach((p, id) => { outNodes[id] = { x: p.x + x, y: p.y + y, w: p.w, h: p.h }; });
      c.edges.forEach((e, id) => { outEdges[id] = { points: e.points.map(p => ({ x: p.x + x, y: p.y + y })) }; });
      x += c.width + o.compGap; rowH = Math.max(rowH, c.height); maxX = Math.max(maxX, x - o.compGap);
    };
    multi.forEach(put);
    if (multi.length && singles.length) { y += rowH + o.compGap; x = 0; rowH = 0; }
    singles.forEach(put);
    return { nodes: outNodes, edges: outEdges, width: maxX, height: y + rowH };
  }

  root.mesaLayout = layout;
  if (typeof module !== 'undefined' && module.exports) module.exports = layout;
})(typeof window !== 'undefined' ? window : globalThis);
