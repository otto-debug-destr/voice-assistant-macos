"use strict";
/* L'orbe de Jarvis : le réseau de notes rendu comme une sphère de particules reliées, entourée d'un HUD à anneaux.
   Couches : coque filaire · poussière (3 500 particules) · notes (étoiles) · liens (arcs) · anneaux gradués · noyau lumineux
             + HUD 2D (anneaux à graduations, balayage radar, spectre vocal circulaire, repères clignotants).
   L'orbe réagit à l'état (repos / écoute / réflexion / parole) et au niveau audio réel de la voix de Jarvis. */
const Orb = (() => {
  if (typeof THREE === "undefined") {          // Three.js injoignable (hors ligne) : pas d'orbe, mais la voix et le reste du HUD fonctionnent
    const no = () => null;
    return { init: no, set: no, add: no, light: no, clear: no, focus: no, project: no, pick: no, setState: no, setAudio: no, labelOf: () => "", set onPick(f) {}, get ready() { return false; } };
  }
  const R = 1.15, ARC = 20;
  const TINTS = { idle: [0.10, 0.89, 1.0], listening: [1.0, 0.72, 0.24], thinking: [0.62, 0.48, 1.0], speaking: [0.72, 1.0, 1.0] };
  const GROUP_MUL = [[1, 1, 1], [0.72, 0.95, 1.15], [0.92, 0.82, 1.18], [0.78, 1.12, 0.95], [1.12, 0.95, 0.78], [0.86, 0.9, 1.22]];
  const REDUCED = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const st = { state: "idle", tint: [...TINTS.idle], level: 0, targetLevel: 0, spectrum: null, t: 0, spin: 0, focusUntil: 0, drag: null, vel: { x: 0, y: 0 }, zoom: 1, hover: null };
  let renderer, scene, camera, root, cv, hud, hctx, W = 0, H = 0, dpr = 1, tmpV = new THREE.Vector3();
  let dust, nodesPts, linksLines, shell, rings = [], core, halo, uniforms;
  let nodes = [], links = [], idx = new Map(), lit = [], litTarget = new Set(), pulseAt = new Map(), targetQ = null;
  let onPick = () => {};

  const rnd = (a, b) => a + Math.random() * (b - a);
  function fib(i, n) { const y = 1 - (i + 0.5) * 2 / n, r = Math.sqrt(1 - y * y), th = i * 2.399963229728653; return new THREE.Vector3(Math.cos(th) * r, y, Math.sin(th) * r); }
  function glowTex() {
    const c = document.createElement("canvas"); c.width = c.height = 256; const g = c.getContext("2d");
    const gr = g.createRadialGradient(128, 128, 0, 128, 128, 128);
    for (let i = 0; i <= 24; i++) { const r = i / 24; gr.addColorStop(r, `rgba(255,255,255,${(Math.exp(-3.6 * r * r) * (1 - r * r * r * r)).toFixed(4)})`); }   // gaussienne : aucun bord visible
    g.fillStyle = gr; g.fillRect(0, 0, 256, 256); return new THREE.CanvasTexture(c);
  }

  const POINT_VS = `
    uniform float uTime, uLevel, uPixel; attribute float aSize, aAlpha, aPhase, aLit; attribute vec3 aCol;
    varying float vA, vLit; varying vec3 vCol;
    void main(){
      vec3 p = position; vec3 n = normalize(p);
      float wob = sin(uTime*1.3 + aPhase*6.2831)*0.006 + uLevel*0.06*sin(uTime*9.0 + aPhase*40.0)*(0.4+aPhase);
      p += n*wob;
      vec4 mv = modelViewMatrix*vec4(p,1.0);
      float tw = 0.78 + 0.22*sin(uTime*2.0 + aPhase*20.0);
      gl_PointSize = aSize*uPixel*(1.0 + aLit*1.5 + uLevel*0.35)*tw*(4.2/-mv.z);
      gl_Position = projectionMatrix*mv;
      vA = aAlpha; vLit = aLit; vCol = aCol;
    }`;
  const POINT_FS = `
    uniform vec3 uTint; varying float vA, vLit; varying vec3 vCol;
    void main(){
      vec2 c = gl_PointCoord - 0.5; float d = length(c)*2.0; if(d>1.0) discard;
      float core = smoothstep(0.5,0.0,d); float glow = pow(1.0-d,2.2);
      float ring = smoothstep(0.08,0.0,abs(d-0.78))*vLit*0.8;
      vec3 col = mix(uTint*vCol, vec3(1.0), vLit*0.75 + core*0.4);
      float a = (glow*0.8 + core*0.7 + ring)*vA*(0.6 + vLit*0.9);
      gl_FragColor = vec4(col, a);
    }`;
  const LINE_VS = `
    uniform float uTime; attribute float aLit, aT; varying float vLit, vT;
    void main(){ vLit = aLit; vT = aT; gl_Position = projectionMatrix*modelViewMatrix*vec4(position,1.0); }`;
  const LINE_FS = `
    uniform vec3 uTint; uniform float uTime; varying float vLit, vT;
    void main(){
      float fade = sin(vT*3.14159);
      float pulse = smoothstep(0.82,1.0,sin((vT - uTime*0.55)*6.2831)*0.5+0.5);
      vec3 col = mix(uTint, vec3(1.0), vLit*0.85 + pulse*vLit*0.4);
      float a = fade*(0.2 + 0.07*sin(uTime*0.8 + vT*9.0)) + vLit*fade*(0.8 + pulse*0.6);
      gl_FragColor = vec4(col, a);
    }`;

  function pointsMaterial() {
    return new THREE.ShaderMaterial({ uniforms, vertexShader: POINT_VS, fragmentShader: POINT_FS, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending });
  }

  function init(canvas, hudCanvas) {
    cv = canvas; hud = hudCanvas; hctx = hud.getContext("2d");
    renderer = new THREE.WebGLRenderer({ canvas: cv, antialias: true, alpha: true, powerPreference: "high-performance" });
    renderer.setClearColor(0x000000, 0);
    scene = new THREE.Scene(); camera = new THREE.PerspectiveCamera(45, 1, 0.1, 50);
    root = new THREE.Group(); root.position.y = 0.2; scene.add(root);
    uniforms = { uTime: { value: 0 }, uLevel: { value: 0 }, uPixel: { value: 1 }, uTint: { value: new THREE.Color(...TINTS.idle) } };

    // 1. coque filaire (méridiens + parallèles)
    const seg = [];
    for (let m = 0; m < 24; m++) { const a = m / 24 * Math.PI * 2; for (let i = 0; i < 90; i++) { const p0 = i / 90 * Math.PI - Math.PI / 2, p1 = (i + 1) / 90 * Math.PI - Math.PI / 2;
      seg.push(Math.cos(p0) * Math.cos(a) * R, Math.sin(p0) * R, Math.cos(p0) * Math.sin(a) * R, Math.cos(p1) * Math.cos(a) * R, Math.sin(p1) * R, Math.cos(p1) * Math.sin(a) * R); } }
    for (let l = -4; l <= 4; l++) { const ph = l / 5 * (Math.PI / 2), r = Math.cos(ph) * R, y = Math.sin(ph) * R; for (let i = 0; i < 120; i++) { const a0 = i / 120 * Math.PI * 2, a1 = (i + 1) / 120 * Math.PI * 2; seg.push(Math.cos(a0) * r, y, Math.sin(a0) * r, Math.cos(a1) * r, y, Math.sin(a1) * r); } }
    const sg = new THREE.BufferGeometry(); sg.setAttribute("position", new THREE.Float32BufferAttribute(seg, 3));
    shell = new THREE.LineSegments(sg, new THREE.LineBasicMaterial({ color: 0x19e3ff, transparent: true, opacity: 0.07, blending: THREE.AdditiveBlending, depthWrite: false }));
    root.add(shell);

    // 2. poussière : couche de surface + volume intérieur
    const N = 3500, pos = new Float32Array(N * 3), size = new Float32Array(N), alpha = new Float32Array(N), phase = new Float32Array(N), lit0 = new Float32Array(N), col = new Float32Array(N * 3);
    for (let i = 0; i < N; i++) {
      const surf = i < 2700, d = new THREE.Vector3().randomDirection(), r = surf ? R * rnd(0.94, 1.1) : R * Math.pow(Math.random(), 0.6) * 0.86;
      pos.set([d.x * r, d.y * r, d.z * r], i * 3); size[i] = surf ? rnd(2.6, 5.4) : rnd(1.8, 3.6); alpha[i] = surf ? rnd(0.55, 1.0) : rnd(0.25, 0.6); phase[i] = Math.random(); col.set([1, 1, 1], i * 3);
    }
    const dg = new THREE.BufferGeometry();
    dg.setAttribute("position", new THREE.BufferAttribute(pos, 3)); dg.setAttribute("aSize", new THREE.BufferAttribute(size, 1)); dg.setAttribute("aAlpha", new THREE.BufferAttribute(alpha, 1));
    dg.setAttribute("aPhase", new THREE.BufferAttribute(phase, 1)); dg.setAttribute("aLit", new THREE.BufferAttribute(lit0, 1)); dg.setAttribute("aCol", new THREE.BufferAttribute(col, 3));
    dust = new THREE.Points(dg, pointsMaterial()); root.add(dust);

    // 3. anneaux gradués (3 axes, 3 vitesses) : arcs fragmentés + graduations
    [[1.3, 0.35, 0.0, 0.11, 0.5], [1.46, -0.9, 0.5, -0.07, 0.34], [1.64, 1.25, -0.4, 0.045, 0.26]].forEach(([r, rx, rz, sp, op]) => {
      const g = new THREE.Group(), s = [];
      let a = Math.random() * 6; const end = a + Math.PI * 2;
      while (a < end) { const len = rnd(0.25, 1.1), gap = rnd(0.06, 0.3); const steps = Math.ceil(len / 0.05); for (let k = 0; k < steps; k++) { const a0 = a + len * k / steps, a1 = a + len * (k + 1) / steps; s.push(Math.cos(a0) * r, 0, Math.sin(a0) * r, Math.cos(a1) * r, 0, Math.sin(a1) * r); } a += len + gap; }
      const lg = new THREE.BufferGeometry(); lg.setAttribute("position", new THREE.Float32BufferAttribute(s, 3));
      const ln = new THREE.LineSegments(lg, new THREE.LineBasicMaterial({ color: 0x19e3ff, transparent: true, opacity: op, blending: THREE.AdditiveBlending, depthWrite: false }));
      const tk = [], tn = 90; for (let k = 0; k < tn; k++) { const aa = k / tn * Math.PI * 2, long = k % 5 === 0, r0 = r - (long ? 0.05 : 0.025); tk.push(Math.cos(aa) * r0, 0, Math.sin(aa) * r0, Math.cos(aa) * r, 0, Math.sin(aa) * r); }
      const tg = new THREE.BufferGeometry(); tg.setAttribute("position", new THREE.Float32BufferAttribute(tk, 3));
      const tl = new THREE.LineSegments(tg, new THREE.LineBasicMaterial({ color: 0x19e3ff, transparent: true, opacity: op * 0.7, blending: THREE.AdditiveBlending, depthWrite: false }));
      g.add(ln, tl); g.rotation.x = rx; g.rotation.z = rz; g.userData = { sp, ln, tl, op }; root.add(g); rings.push(g);
    });

    // 4. noyau et halo (additifs)
    const tex = glowTex();
    core = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, color: 0x19e3ff, transparent: true, opacity: 0.3, blending: THREE.AdditiveBlending, depthWrite: false })); core.scale.set(1.7, 1.7, 1); root.add(core);
    halo = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, color: 0x19e3ff, transparent: true, opacity: 0.09, blending: THREE.AdditiveBlending, depthWrite: false })); halo.scale.set(4.6, 4.6, 1); root.add(halo);

    root.quaternion.setFromEuler(new THREE.Euler(0.28, 0.6, 0));
    resize(); addEventListener("resize", resize); bindPointer();
    requestAnimationFrame(frame);
  }

  function resize() {
    W = innerWidth; H = innerHeight; dpr = Math.min(devicePixelRatio || 1, 2);
    renderer.setPixelRatio(dpr); renderer.setSize(W, H, false); cv.style.width = W + "px"; cv.style.height = H + "px";
    hud.width = W * dpr; hud.height = H * dpr; hud.style.width = W + "px"; hud.style.height = H + "px"; hctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    camera.aspect = W / H; uniforms.uPixel.value = dpr * Math.max(1.0, Math.min(W, H) / 640);
    updateCamera();
  }
  function orbPx() { return Math.min(W, H) * (W < 700 ? 0.28 : 0.27); }        // rayon écran visé de l'orbe
  function updateCamera() { camera.position.set(0, 0, (R * (H / 2)) / (orbPx() * Math.tan(THREE.MathUtils.degToRad(22.5))) / st.zoom); camera.updateProjectionMatrix(); }

  /* ---------- données : notes = étoiles, liens = arcs ---------- */
  function set(ns, ls) {
    nodes = []; idx.clear();
    const groups = [...new Set(ns.map((n) => n.group))];
    const anchors = groups.map((g, i) => fib(i, groups.length));
    ns.forEach((n) => {
      const gi = groups.indexOf(n.group), a = anchors[gi];
      const off = new THREE.Vector3().randomDirection().multiplyScalar(rnd(0.12, 0.62)); const p = a.clone().add(off).normalize().multiplyScalar(R * rnd(0.985, 1.03));
      const o = { id: n.id, label: n.label, group: n.group, gi, pos: p }; nodes.push(o); idx.set(n.id, o);
    });
    links = ls.map((l) => ({ a: typeof l.source === "object" ? l.source.id : l.source, b: typeof l.target === "object" ? l.target.id : l.target }));
    build();
  }
  function add(node, newLinks, nearId) {
    const near = idx.get(nearId), base = near ? near.pos.clone() : new THREE.Vector3().randomDirection();
    const gi = [...new Set(nodes.map((n) => n.group))].indexOf(node.group);
    const p = base.add(new THREE.Vector3().randomDirection().multiplyScalar(0.25)).normalize().multiplyScalar(R);
    const o = { id: node.id, label: node.label, group: node.group, gi: Math.max(0, gi), pos: p }; nodes.push(o); idx.set(node.id, o);
    (newLinks || []).forEach((l) => links.push({ a: typeof l.source === "object" ? l.source.id : l.source, b: typeof l.target === "object" ? l.target.id : l.target }));
    pulseAt.set(node.id, st.t); build();
  }
  function build() {
    if (nodesPts) { root.remove(nodesPts); nodesPts.geometry.dispose(); } if (linksLines) { root.remove(linksLines); linksLines.geometry.dispose(); }
    const n = nodes.length; lit = nodes.map(() => 0);
    const pos = new Float32Array(n * 3), size = new Float32Array(n).fill(19), al = new Float32Array(n).fill(1), ph = new Float32Array(n), lt = new Float32Array(n), col = new Float32Array(n * 3);
    nodes.forEach((o, i) => { pos.set([o.pos.x, o.pos.y, o.pos.z], i * 3); ph[i] = Math.random(); col.set(GROUP_MUL[o.gi % GROUP_MUL.length], i * 3); });
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(pos, 3)); g.setAttribute("aSize", new THREE.BufferAttribute(size, 1)); g.setAttribute("aAlpha", new THREE.BufferAttribute(al, 1));
    g.setAttribute("aPhase", new THREE.BufferAttribute(ph, 1)); g.setAttribute("aLit", new THREE.BufferAttribute(lt, 1)); g.setAttribute("aCol", new THREE.BufferAttribute(col, 3));
    nodesPts = new THREE.Points(g, pointsMaterial()); root.add(nodesPts);
    // arcs : courbe de Bézier soulevée au-dessus de la sphère
    const ok = links.filter((l) => idx.has(l.a) && idx.has(l.b)); const P = [], T = [], L = [];
    ok.forEach((l, k) => {
      const A = idx.get(l.a).pos, B = idx.get(l.b).pos, an = A.clone().normalize(), bn = B.clone().normalize();
      const w = Math.acos(Math.min(1, Math.max(-1, an.dot(bn)))) || 0.001, sw = Math.sin(w), lift = 0.05 + 0.3 * (w / Math.PI);
      let prev = A.clone();
      for (let i = 1; i <= ARC; i++) {
        const t = i / ARC, d = new THREE.Vector3().addScaledVector(an, Math.sin((1 - t) * w) / sw).addScaledVector(bn, Math.sin(t * w) / sw).normalize();
        const q = d.multiplyScalar(R * (1 + lift * Math.sin(Math.PI * t)));                 // arc porté par la sphère, soulevé au milieu
        P.push(prev.x, prev.y, prev.z, q.x, q.y, q.z); T.push((i - 1) / ARC, t); L.push(0, 0); prev = q;
      }
      l._k = k;
    });
    const lg = new THREE.BufferGeometry(); lg.setAttribute("position", new THREE.Float32BufferAttribute(P, 3)); lg.setAttribute("aT", new THREE.Float32BufferAttribute(T, 1)); lg.setAttribute("aLit", new THREE.Float32BufferAttribute(L, 1));
    linksLines = new THREE.LineSegments(lg, new THREE.ShaderMaterial({ uniforms, vertexShader: LINE_VS, fragmentShader: LINE_FS, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending }));
    linksLines.userData.ok = ok; root.add(linksLines);
  }

  /* ---------- interactions publiques ---------- */
  function light(ids) {
    litTarget = new Set();
    ids.forEach((id) => { litTarget.add(id); links.forEach((l) => { if (l.a === id) litTarget.add(l.b); if (l.b === id) litTarget.add(l.a); }); });
  }
  function clear() { litTarget = new Set(); }
  function focus(id) {
    const o = idx.get(id); if (!o) return;
    targetQ = new THREE.Quaternion().setFromUnitVectors(o.pos.clone().normalize(), new THREE.Vector3(0, 0.12, 1).normalize());
    st.focusUntil = st.t + 7;
  }
  function project(id) {
    const o = idx.get(id); if (!o) return null;
    const v = o.pos.clone().applyQuaternion(root.quaternion), front = v.z > -0.05;
    tmpV.copy(o.pos).applyMatrix4(root.matrixWorld).project(camera);
    return { x: (tmpV.x * 0.5 + 0.5) * W, y: (-tmpV.y * 0.5 + 0.5) * H, visible: front };
  }
  function pick(x, y) {
    let best = null, bd = 20; nodes.forEach((o) => { const p = project(o.id); if (p && p.visible) { const d = Math.hypot(p.x - x, p.y - y); if (d < bd) { bd = d; best = o.id; } } }); return best;
  }
  function setState(s) { st.state = s in TINTS ? s : "idle"; }
  function setAudio(level, spectrum) { st.targetLevel = level; st.spectrum = spectrum; }
  function labelOf(id) { const o = idx.get(id); return o ? o.label : ""; }

  function bindPointer() {
    let down = null;
    cv.addEventListener("pointerdown", (e) => { down = { x: e.clientX, y: e.clientY, moved: 0 }; st.drag = { x: e.clientX, y: e.clientY }; st.focusUntil = 0; targetQ = null; cv.setPointerCapture(e.pointerId); });
    cv.addEventListener("pointermove", (e) => {
      if (st.drag) { const dx = e.clientX - st.drag.x, dy = e.clientY - st.drag.y; st.drag = { x: e.clientX, y: e.clientY }; down.moved += Math.abs(dx) + Math.abs(dy);
        const q = new THREE.Quaternion().setFromEuler(new THREE.Euler(dy * 0.006, dx * 0.006, 0)); root.quaternion.premultiply(q); st.vel = { x: dx * 0.006, y: dy * 0.006 }; }
      else { const id = pick(e.clientX, e.clientY); if (id !== st.hover) { st.hover = id; cv.style.cursor = id != null ? "pointer" : "grab"; } }
    });
    cv.addEventListener("pointerup", (e) => { const wasClick = down && down.moved < 5; st.drag = null; if (wasClick) { const id = pick(e.clientX, e.clientY); if (id != null) onPick(id); } });
    cv.addEventListener("wheel", (e) => { e.preventDefault(); st.zoom = Math.min(1.7, Math.max(0.7, st.zoom * (e.deltaY < 0 ? 1.06 : 0.94))); updateCamera(); }, { passive: false });
    cv.style.cursor = "grab";
  }

  /* ---------- boucle ---------- */
  let last = performance.now();
  function frame(now) {
    requestAnimationFrame(frame);
    const dt = Math.min(0.05, (now - last) / 1000); last = now; st.t += dt;
    const mot = REDUCED ? 0.25 : 1;
    // tint
    const tgt = TINTS[st.state]; for (let i = 0; i < 3; i++) st.tint[i] += (tgt[i] - st.tint[i]) * Math.min(1, dt * 3.5);
    uniforms.uTint.value.setRGB(...st.tint); uniforms.uTime.value = st.t;
    // niveau audio (attaque rapide, relâchement lent) ; en écoute : respiration douce
    let want = st.targetLevel; if (st.state === "listening") want = Math.max(want, 0.12 + 0.08 * Math.sin(st.t * 2.2)); if (st.state === "thinking") want = Math.max(want, 0.1 + 0.06 * Math.sin(st.t * 5));
    st.level += (want - st.level) * Math.min(1, dt * (want > st.level ? 14 : 4)); uniforms.uLevel.value = st.level * mot;
    // rotation : repos lent · réflexion rapide · focus animé vers la note citée
    const spin = { idle: 0.07, listening: 0.1, thinking: 0.85, speaking: 0.14 }[st.state] * mot;
    if (!st.drag) {
      if (targetQ && st.t < st.focusUntil) { root.quaternion.slerp(targetQ, Math.min(1, dt * 2.6)); }
      else { const q = new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), spin * dt); root.quaternion.premultiply(q); targetQ = null; }
      if (Math.abs(st.vel.x) + Math.abs(st.vel.y) > 1e-4) { root.quaternion.premultiply(new THREE.Quaternion().setFromEuler(new THREE.Euler(st.vel.y, st.vel.x, 0))); st.vel.x *= 0.94; st.vel.y *= 0.94; }
    }
    root.quaternion.normalize();
    // anneaux
    rings.forEach((g, i) => { g.rotation.y += g.userData.sp * dt * (st.state === "thinking" ? 6 : 1) * mot; const c = st.tint; g.userData.ln.material.color.setRGB(c[0], c[1], c[2]); g.userData.tl.material.color.setRGB(c[0], c[1], c[2]); });
    shell.material.color.setRGB(...st.tint);
    const breath = 1 + st.level * 0.35 + 0.03 * Math.sin(st.t * 1.4);
    core.material.color.setRGB(...st.tint); core.scale.setScalar(1.7 * breath); core.material.opacity = 0.15 + st.level * 0.5;
    halo.material.color.setRGB(...st.tint); halo.scale.setScalar(4.6 * (1 + st.level * 0.12)); halo.material.opacity = 0.08 + st.level * 0.14;
    // allumage progressif des notes et des arcs
    if (nodesPts) {
      const a = nodesPts.geometry.attributes.aLit, sz = nodesPts.geometry.attributes.aSize;
      nodes.forEach((o, i) => { const tv = litTarget.has(o.id) ? 1 : 0; lit[i] += (tv - lit[i]) * Math.min(1, dt * 5); a.array[i] = lit[i]; const p = pulseAt.get(o.id); if (p != null) { const k = st.t - p; if (k > 3) pulseAt.delete(o.id); else a.array[i] = Math.max(a.array[i], Math.sin(Math.min(1, k / 3) * Math.PI) * 1.2); }
        sz.array[i] = litTarget.size && !litTarget.has(o.id) ? 13 : 19; });
      a.needsUpdate = true; sz.needsUpdate = true;
      const ok = linksLines.userData.ok, la = linksLines.geometry.attributes.aLit;
      ok.forEach((l, k) => { const v = Math.min(lit[nodes.indexOf(idx.get(l.a))] || 0, lit[nodes.indexOf(idx.get(l.b))] || 0); for (let s = 0; s < ARC * 2; s++) la.array[k * ARC * 2 + s] = v; });
      la.needsUpdate = true;
    }
    renderer.render(scene, camera);
    drawHud(dt);
  }

  /* ---------- HUD 2D : anneaux à graduations, balayage radar, spectre circulaire, repères ---------- */
  function drawHud(dt) {
    const c = hctx, cx = W / 2, cy = (() => { tmpV.set(0, root.position.y, 0).project(camera); return (-tmpV.y * 0.5 + 0.5) * H; })(), rp = orbPx() * st.zoom, t = st.t, mot = REDUCED ? 0.25 : 1;
    const [r, g, b] = st.tint.map((v) => Math.round(Math.min(1, v) * 255)), col = (a) => `rgba(${r},${g},${b},${a})`;
    c.clearRect(0, 0, W, H); c.lineCap = "round";
    const speaking = st.state === "speaking", active = st.state !== "idle";
    // balayage radar (secteur dégradé)
    const sw = t * (st.state === "thinking" ? 2.2 : 0.7) * mot, span = 0.9;
    c.save(); c.translate(cx, cy); c.rotate(sw);
    const gr = c.createRadialGradient(0, 0, rp * 1.02, 0, 0, rp * 1.62); gr.addColorStop(0, col(active ? 0.11 : 0.06)); gr.addColorStop(1, col(0));
    c.fillStyle = gr; c.beginPath(); c.moveTo(0, 0); c.arc(0, 0, rp * 1.62, -span, 0); c.closePath(); c.fill();
    c.strokeStyle = col(0.55); c.lineWidth = 1; c.beginPath(); c.moveTo(rp * 1.02, 0); c.lineTo(rp * 1.62, 0); c.stroke(); c.restore();
    // cercles fins
    c.lineWidth = 1; [[1.2, 0.22], [1.36, 0.14], [1.5, 0.12], [1.7, 0.1]].forEach(([k, a]) => { c.strokeStyle = col(a); c.beginPath(); c.arc(cx, cy, rp * k, 0, 7); c.stroke(); });
    // anneau gradué (120 graduations) qui tourne
    c.save(); c.translate(cx, cy); c.rotate(t * 0.05 * mot);
    for (let i = 0; i < 120; i++) { const a = i / 120 * Math.PI * 2, long = i % 10 === 0, mid = i % 5 === 0, r0 = rp * (long ? 1.45 : mid ? 1.47 : 1.485), r1 = rp * 1.5; c.strokeStyle = col(long ? 0.7 : mid ? 0.45 : 0.25); c.lineWidth = long ? 1.6 : 1; c.beginPath(); c.moveTo(Math.cos(a) * r0, Math.sin(a) * r0); c.lineTo(Math.cos(a) * r1, Math.sin(a) * r1); c.stroke(); }
    c.restore();
    // arcs épais en sens inverse + repères triangulaires
    c.save(); c.translate(cx, cy); c.rotate(-t * 0.11 * mot); c.lineWidth = 2.4;
    [[0.15, 0.7], [1.9, 0.5], [3.4, 0.85], [5.0, 0.35]].forEach(([a0, len], i) => { c.strokeStyle = col(0.5 - i * 0.06); c.beginPath(); c.arc(0, 0, rp * 1.7, a0, a0 + len); c.stroke(); });
    c.restore();
    c.fillStyle = col(0.85);
    for (let i = 0; i < 4; i++) { const a = i * Math.PI / 2 + Math.PI / 4; c.save(); c.translate(cx + Math.cos(a) * rp * 1.83, cy + Math.sin(a) * rp * 1.83); c.rotate(a + Math.PI / 2); c.beginPath(); c.moveTo(0, -6); c.lineTo(5, 4); c.lineTo(-5, 4); c.closePath(); c.fill(); c.restore(); }
    // points de données clignotants sur l'anneau externe
    for (let i = 0; i < 7; i++) { const a = t * 0.2 * mot + i * 0.9, on = Math.sin(t * 2.4 + i * 1.7) > 0.1; if (on) { c.fillStyle = col(0.9); c.beginPath(); c.arc(cx + Math.cos(a) * rp * 1.7, cy + Math.sin(a) * rp * 1.7, 2.4, 0, 7); c.fill(); } }
    // spectre vocal circulaire (96 barres) : réel si l'analyseur est branché, sinon respiration
    const bars = 96, base = rp * 1.13; c.lineWidth = Math.max(1.6, rp * 0.011);
    for (let i = 0; i < bars; i++) {
      const a = i / bars * Math.PI * 2 - Math.PI / 2; let v;
      if (st.spectrum) { const j = Math.floor(Math.abs((i / bars) * 2 - 1) * (st.spectrum.length * 0.62)); v = (st.spectrum[j] || 0) / 255; }
      else v = st.level * (0.35 + 0.65 * Math.abs(Math.sin(t * 6 + i * 0.7) * Math.sin(t * 2.3 + i * 0.19)));
      const h = rp * (0.012 + v * (speaking ? 0.17 : 0.1)); c.strokeStyle = col(0.25 + v * 0.75);
      c.beginPath(); c.moveTo(cx + Math.cos(a) * base, cy + Math.sin(a) * base); c.lineTo(cx + Math.cos(a) * (base + h), cy + Math.sin(a) * (base + h)); c.stroke();
    }
    if (!REDUCED) { c.fillStyle = col(0.06); for (let i = 0; i < 2; i++) { const y = ((t * 40 + i * H / 2) % H); c.fillRect(0, y, W, 1); } }   // fine ligne de balayage horizontal
  }

  const dbg = { get state() { return st; } };
  return { dbg, init, set, add, light, clear, focus, project, pick, setState, setAudio, labelOf, set onPick(f) { onPick = f; }, get ready() { return !!renderer; } };
})();
