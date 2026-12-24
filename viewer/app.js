"use strict";
/* Jarvis : logique de l'interface. Tout ce qui vient du serveur ou du modèle est affiché en TEXTE (textContent), jamais en HTML. */

const QS = new URLSearchParams(location.search);
const VOICE_PREF = QS.get("voice") || (() => { try { return localStorage.getItem("jarvis-voice") || ""; } catch (e) { return ""; } })();
const $ = (id) => document.getElementById(id);
const GRAPH_DATA = typeof GRAPH !== "undefined" ? GRAPH : { nodes: [], links: [] };
const state = { lang: "fr-FR", unlocked: false, lastCard: 0, booted: false, busy: false, share: null, greeting: "Bonjour, monsieur.", cardsPrimed: false,
  muted: QS.get("mute") === "1", agent: "", offline: false, hint: false,
  showText: (() => { try { return localStorage.getItem("jarvis-text") === "1"; } catch (e) { return false; } })() };
const NOTES = new Map(GRAPH_DATA.nodes.map((n) => [n.id, n]));

/* ───────── un seul libellé d'état au centre : veille · écoute · analyse (ou l'agent au travail) · réponse ───────── */
const LABELS = { idle: "EN VEILLE", listening: "ÉCOUTE", thinking: "ANALYSE", speaking: "RÉPONSE" };
function setStatus(s) {
  document.body.dataset.state = s; Orb.setState(s);
  $("status").textContent = s === "idle" && state.offline ? "HORS LIGNE" : s === "thinking" && state.agent ? state.agent : LABELS[s];
}
function refreshIdleStatus() { setStatus(Speaker.active() ? "speaking" : state.busy ? "thinking" : Ears.isOpen() ? "listening" : "idle"); }

/* ───────── voix de sortie : audio du serveur planifié SANS coupure (WebAudio), voix du navigateur en secours ───────── */
const Speaker = {
  items: [], epoch: 0, playhead: 0, spokeAnything: false, useServer: false, voice: null, actx: null, said: [],
  active() { return this.items.length > 0; },
  ctx() {
    if (!this.actx) {
      this.actx = new (window.AudioContext || window.webkitAudioContext)();
      this.an = this.actx.createAnalyser(); this.an.fftSize = 256; this.an.smoothingTimeConstant = 0.72;   // spectre réel de la voix -> orbe
      this.gain = this.actx.createGain(); this.an.connect(this.gain); this.gain.connect(this.actx.destination);   // volume : baisse quand vous parlez par-dessus
      this.freq = new Uint8Array(this.an.frequencyBinCount);
    }
    if (this.actx.state === "suspended") this.actx.resume();
    return this.actx;
  },
  pick() {
    if (this.voice) return this.voice;
    const vs = speechSynthesis.getVoices();
    if (!vs.length) return null;
    const base = state.lang.slice(0, 2).toLowerCase();
    const score = (v) => {
      let s = 0; const n = v.name.toLowerCase(), l = v.lang.replace("_", "-").toLowerCase();
      if (VOICE_PREF && n.includes(VOICE_PREF.toLowerCase())) s += 100;
      if (l === state.lang.toLowerCase()) s += 5; else if (l.startsWith(base)) s += 3; else return -1;
      if (/premium|enhanced|améliorée|siri|neural|natural/.test(n)) s += 6;
      if (/google/.test(n)) s += 4;
      if (/thomas|henri|remy|paul|antoine|male|homme/.test(n)) s += 3;
      if (/eddy|flo\b|grandma|grandpa|reed|rocko|sandy|shelley|bad news|bubbles|jester|organ|superstar|whisper|zarvox|trinoids|wobble/.test(n)) s -= 8;
      if (v.localService) s += 1;
      return s;
    };
    const best = vs.map((v) => [score(v), v]).filter((x) => x[0] >= 0).sort((a, b) => b[0] - a[0])[0];
    this.voice = best ? best[1] : null;
    return this.voice;
  },
  /* Chargement + décodage + retrait du silence de début/fin (chaque clip MP3 en ajoute) : la jonction entre phrases devient inaudible. */
  async load(text) {
    for (let i = 0; i < 4; i++) {                                     // Edge coupe parfois : on réessaie, jamais une autre voix
      const c = await this.load1(text);
      if (c) return c;
      await new Promise((ok) => setTimeout(ok, 600 * (i + 1)));
    }
    return null;
  },
  async load1(text) {
    try {
      const r = await fetch("/tts", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text }) });
      if (!r.ok) return null;
      const buf = await this.ctx().decodeAudioData(await r.arrayBuffer());
      const d = buf.getChannelData(0), thr = 0.012, sr = buf.sampleRate;
      let s = 0, e = d.length - 1;
      while (s < e && Math.abs(d[s]) < thr) s++;
      while (e > s && Math.abs(d[e]) < thr) e--;
      const pad = Math.round(0.025 * sr);
      const from = Math.max(0, s - pad), to = Math.min(d.length, e + pad);
      return { buf, offset: from / sr, dur: Math.max(0.05, (to - from) / sr) };
    } catch (err) { return null; }
  },
  /* La SEULE fonction qui parle : le mode muet et le déverrouillage audio y sont vérifiés, rien ne les contourne. */
  say(text) {
    text = (text || "").replace(/\s+/g, " ").trim();
    if (state.muted || !text || !state.unlocked) return;
    this.said = this.said.filter((x) => Date.now() - x.at < 30000).concat({ at: Date.now(), text });   // ce qu'il vient de dire : repère son propre écho
    const item = { text, epoch: this.epoch, state: "wait", clip: undefined };
    this.items.push(item);
    if (this.useServer) { this.ctx(); this.load(text).then((c) => { if (item.epoch !== this.epoch) return; item.clip = c; this.pump(); }); }
    else this.pump();
  },
  /* Planifie dans l'ordre tout ce qui est prêt, bout à bout, sans attendre la fin du précédent. */
  pump() {
    for (const it of this.items) {
      if (it.state !== "wait") continue;
      if (this.items.some((x) => x.state === "browser")) return;             // une phrase en voix de secours est en cours : on attend son tour
      if (this.useServer && it.clip === undefined) return;                    // pas encore prêt : on garde l'ordre
      if (this.useServer && it.clip) { this.schedule(it); continue; }
      if (this.useServer) { $("answer").classList.remove("vh"); this.finish(it); continue; }   // clip en échec : le texte S'AFFICHE, jamais une autre voix
      this.speakBrowser(it); return;                                          // pas de serveur du tout
    }
  },
  markStart(delayMs) {
    if (this.spokeAnything) return;
    this.spokeAnything = true;
    setTimeout(() => { if (this.items.length) { setStatus("speaking"); Ears.speechStarted(); } }, Math.max(0, delayMs));
  },
  schedule(it) {
    const a = this.ctx(), c = it.clip;
    const src = a.createBufferSource(); src.buffer = c.buf; src.connect(this.an);
    const at = Math.max(a.currentTime + 0.03, this.playhead);
    src.start(at, c.offset, c.dur);
    this.playhead = at + c.dur;
    it.state = "sched"; it.src = src;
    this.markStart((at - a.currentTime) * 1000);
    src.onended = () => this.finish(it);
  },
  speakBrowser(it) {
    if (!("speechSynthesis" in window)) return this.finish(it);
    it.state = "browser";
    const u = new SpeechSynthesisUtterance(it.text);
    const v = this.pick(); if (v) { u.voice = v; u.lang = v.lang; } else u.lang = state.lang;
    u.rate = 1.0; u.pitch = 0.9;
    u.onstart = () => this.markStart(0);
    u.onend = u.onerror = () => { this.finish(it); this.pump(); };
    speechSynthesis.speak(u);
  },
  finish(it) {
    if (!this.items.includes(it)) return;
    this.items = this.items.filter((x) => x !== it);
    if (!this.items.length) { this.spokeAnything = false; this.playhead = 0; Ears.speechEnded(); refreshIdleStatus(); }
  },
  duck(on) { if (this.gain) this.gain.gain.setTargetAtTime(on ? 0.12 : 1, this.actx.currentTime, 0.05); },
  stop() {
    this.epoch++; this.duck(false);
    for (const it of this.items) { if (it.src) { it.src.onended = null; try { it.src.stop(); } catch (e) {} } }
    this.items = []; this.playhead = 0; this.spokeAnything = false;
    try { speechSynthesis.cancel(); } catch (e) {}
    refreshIdleStatus();
  },
};
if ("speechSynthesis" in window) speechSynthesis.onvoiceschanged = () => { Speaker.voice = null; };

/* Découpe un flux de texte en phrases prononçables au fur et à mesure (les premiers mots partent avant la fin de la génération). */
class SentenceStreamer {
  constructor() { this.buf = ""; this.count = 0; this.pending = ""; }
  push(chunk) {
    this.buf += chunk;
    for (;;) {
      let cut = -1;
      const re = /([.!?…]+["»)]*|\n+)(\s|$)/g; let x;
      while ((x = re.exec(this.buf))) {
        const end = x.index + x[1].length;
        if (/\d$/.test(this.buf.slice(Math.max(0, x.index - 1), x.index)) && /^\.\d/.test(this.buf.slice(x.index))) continue;   // « 3.5 »
        if (end < this.buf.length || /\n/.test(x[1])) { cut = end; if (end >= 14) break; }
      }
      if (cut < 0 && this.count === 0) {                                          // 1re phrase : on coupe dès une virgule (le son part plus tôt)
        const c = this.buf.search(/[,;:]\s/);
        // jamais de bout isolé : « monsieur. » seul, la voix multilingue le prononce avec un accent étranger
        if (c >= 24 && this.buf.length - c > 24) { this.emit(this.buf.slice(0, c + 1)); this.buf = this.buf.slice(c + 1); continue; }
      }
      if (cut < 0) {
        if (this.buf.length > 160) { const i = this.buf.lastIndexOf(",", 150); if (i > 40 && this.buf.length - i > 24) { this.emit(this.buf.slice(0, i + 1)); this.buf = this.buf.slice(i + 1); continue; } }
        return;
      }
      this.emit(this.buf.slice(0, cut)); this.buf = this.buf.slice(cut);
    }
  }
  emit(s) {
    s = s.trim(); if (!s) return;
    if (this.count === 0) { this.count++; Speaker.say(s); return; }               // 1re phrase : tout de suite (délai minimal)
    this.pending = (this.pending ? this.pending + " " : "") + s;                    // suivantes : blocs d'~70 caractères (intonation continue)
    if (this.pending.length >= 70) { this.count++; Speaker.say(this.pending); this.pending = ""; }
  }
  flush(fallbackFull) {
    if (this.buf.trim()) { const b = this.buf.trim(); this.buf = ""; this.emit(b); }
    if (this.pending) { this.count++; Speaker.say(this.pending); this.pending = ""; }
    else if (!this.count && fallbackFull) { this.count++; Speaker.say(fallbackFull); }       // réponse non diffusée (action) : on la dit en entier
    this.buf = "";
  }
}

/* ───────── oreilles : le micro reste dans Chrome, la transcription se fait SUR LE MAC (Whisper, POST /stt) ─────────
   Détection de parole (VAD) par énergie avec plancher de bruit adaptatif. Jarvis ne répond qu'aux phrases qui l'appellent
   (« Jarvis » n'importe où dans la phrase) ; pendant qu'il parle, seul « Jarvis » l'interrompt. Un bruit ne change rien à l'écran. */
const VAD = { FRAME_MS: 20, START_MS: 200, BARGE_MS: 400, MIN_MS: 400, MAX_MS: 15000, PREROLL_MS: 1000, MERGE_MS: 800, OPEN_MS: 20000, MIN_RMS: 0.007 };
const STOP_RE = /^\W*(stop|arr[eê]te(-toi)?|tais[- ]toi|chut|silence|ça suffit|c'est bon|merci)\W*$/i;
const fold = (s) => s.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
const words = (s) => fold(s).split(/[^a-z0-9]+/).filter((w) => w.length > 1);
const Ears = {
  wanted: false, starting: false, stream: null, actx: null, node: null, rate: 48000,
  floor: 0.004, speech: false, run: 0, quiet: 0, frames: [], pre: [], startAt: 0, barged: false,
  endMs: 1500, followMs: 20000, wake: true, bargeIn: true, bargeThr: 0.02, voice: 0,
  openUntil: 0, openTimer: 0, promptAt: 0, pend: null, inflight: 0, queue: Promise.resolve(), errAt: 0,
  configure(v) {
    this.wake = v.wake_word !== false; this.bargeIn = v.barge_in !== false; this.bargeThr = +v.barge_threshold || 0.02;
    this.endMs = +v.end_silence_ms || 1500; this.followMs = Math.max(0, +v.follow_up_s || 0) * 1000;
  },
  toggle() { this.wanted ? this.stop() : this.start(); },
  async start() {
    if (this.wanted || this.starting) return;
    if (typeof AudioWorkletNode === "undefined") { say("Écoute impossible dans ce navigateur : utilisez Google Chrome.", true); return; }
    this.starting = true;
    try {
      this.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 } });
      this.actx = new AudioContext(); this.rate = this.actx.sampleRate;
      await this.actx.audioWorklet.addModule("vad-worklet.js");
      this.node = new AudioWorkletNode(this.actx, "jarvis-tap");
      this.node.port.onmessage = (ev) => this.frame(ev.data);
      this.actx.createMediaStreamSource(this.stream).connect(this.node);
      this.wanted = true;
    } catch (e) { this.release(); say("Micro refusé ou absent : autorisez-le dans Chrome (icône à gauche de l'adresse).", true); }
    this.starting = false; this.paint();
  },
  stop() { this.wanted = false; this.speech = false; this.frames = []; this.pre = []; this.openUntil = 0; this.drop(); this.release(); this.paint(); },
  release() { if (this.stream) this.stream.getTracks().forEach((t) => t.stop()); if (this.actx) this.actx.close(); this.stream = this.actx = this.node = null; },
  paint() { $("btn-mic").classList.toggle("on", this.wanted); $("btn-mic").setAttribute("aria-pressed", String(this.wanted)); refreshIdleStatus(); },
  frame(f) {
    let e = 0; for (let i = 0; i < f.length; i++) e += f[i] * f[i];
    const rms = Math.sqrt(e / f.length), talking = Speaker.active();
    // Plancher de bruit appris SEULEMENT quand personne ne parle (ni vous, ni Jarvis) : l'écho de sa voix ne le fait plus monter.
    if (!this.speech && !talking) this.floor = Math.min(0.05, rms < this.floor ? this.floor * 0.9 + rms * 0.1 : this.floor * 0.995 + rms * 0.005);
    const voiced = rms > Math.max(this.floor * (talking ? 4 : 3), talking ? this.bargeThr : VAD.MIN_RMS);
    if (!this.speech) {
      this.pre.push(f); if (this.pre.length > VAD.PREROLL_MS / VAD.FRAME_MS) this.pre.shift();
      this.run = voiced ? this.run + 1 : Math.max(0, this.run - 1);   // les creux entre syllabes (« Jar-vis, lance ») ne remettent plus à zéro
      if (this.run * VAD.FRAME_MS < (talking ? VAD.BARGE_MS : VAD.START_MS) || (talking && !this.bargeIn)) return;
      this.speech = true; this.barged = talking; this.startAt = Date.now() - this.run * VAD.FRAME_MS;
      this.frames = this.pre.slice(); this.pre = []; this.quiet = 0;
      return;
    }
    this.frames.push(f);
    this.quiet = voiced ? 0 : this.quiet + 1;
    if (this.quiet * VAD.FRAME_MS >= this.endMs || this.frames.length * VAD.FRAME_MS >= VAD.MAX_MS) this.endSegment();
  },
  /* Fin d'une prise de parole : transcription tout de suite, traitement dans l'ordre des prises de parole. */
  endSegment() {
    const frames = this.frames, seg = { startAt: this.startAt, endAt: Date.now(), barged: this.barged, level: loudness(frames) };
    this.speech = false; this.frames = []; this.run = 0; this.barged = false;
    if (frames.length * VAD.FRAME_MS < VAD.MIN_MS) { this.arm(); return; }                       // bruit bref : ignoré
    const res = this.transcribe(encodeWav(frames, this.rate));
    this.inflight++;
    this.queue = this.queue.then(() => res).then((r) => { this.inflight--; this.heard(seg, r); }).catch(() => {});
  },
  async transcribe(wav) {
    const open = this.isOpen() ? "1" : "0";                                                       // conversation ouverte : le serveur vérifie avec Groq
    try { return await (await fetch("/stt", { method: "POST", headers: { "Content-Type": "audio/wav", "X-Jarvis-Open": open }, body: wav })).json(); } catch (e) { return null; }
  },
  heard(seg, r) {
    if (!r || r.error) { this.fail(r); this.arm(); return; }
    const text = (r.text || "").trim(), p = this.pend;
    if (p && seg.startAt - p.endAt <= VAD.MERGE_MS) {                                           // la suite de la demande : on la recolle
      if (text) p.text = (p.text + " " + (r.wake ? r.command : text)).trim();
      p.endAt = seg.endAt; this.arm(); return;
    }
    if (p) { this.drop(); this.fire(p.text); }
    if (!text) { this.arm(); return; }
    const talking = seg.barged || Speaker.active();
    // Suite sans « Jarvis » : seulement une voix aussi forte que la vôtre (une télé ou une vidéo au loin est plus faible).
    const near = !this.voice || seg.level >= this.voice * 0.45;
    const open = talking ? seg.startAt - this.promptAt < 2500 && near : (seg.startAt < this.openUntil && near) || !this.wake;   // en parlant, seule exception : la réponse à « Monsieur ? »
    if (!(r.wake || open) || this.isEcho(text)) return;                                          // bruit, conversation à côté, son propre écho : rien ne change
    if (r.wake) this.voice = seg.level;                                                           // niveau de VOTRE voix, appris à chaque « Jarvis »
    if (talking) interrupt();                                                                     // « Jarvis… » pendant qu'il parle : il se tait tout de suite
    const cmd = r.wake ? r.command : text;
    if (STOP_RE.test(cmd)) { interrupt(); return; }                                               // « Jarvis, stop / tais-toi / ça suffit » : juste se taire
    this.openUntil = 0;
    this.pend = { text: cmd, endAt: seg.endAt, timer: 0 }; refreshIdleStatus(); this.arm();
  },
  /* Attend ~0,8 s après la fin de la demande : si vous reprenez la parole, la suite est recollée avant l'envoi. */
  arm() {
    const p = this.pend; if (!p) return;
    clearTimeout(p.timer);
    if (this.inflight || (this.speech && this.startAt - p.endAt <= VAD.MERGE_MS)) return;       // une suite est en cours : on l'attend
    const wait = p.endAt + VAD.MERGE_MS - Date.now();
    if (wait > 0 || (this.run > 0 && wait > -VAD.START_MS)) { p.timer = setTimeout(() => this.arm(), Math.max(wait, 40)); return; }   // début de parole à confirmer
    this.pend = null; this.fire(p.text);
  },
  fire(text) {
    if (!text) { this.open(VAD.OPEN_MS); this.promptAt = Date.now(); Speaker.say("Monsieur ?"); return; }   // « Jarvis » seul : il attend la suite
    ask(text, true);
  },
  drop() { if (this.pend) clearTimeout(this.pend.timer); this.pend = null; },
  open(ms) { this.openUntil = Math.max(this.openUntil, Date.now() + ms); clearTimeout(this.openTimer); this.openTimer = setTimeout(refreshIdleStatus, ms + 50); refreshIdleStatus(); },
  isOpen() { return this.wanted && (!this.wake || !!this.pend || Date.now() < this.openUntil); },
  /* Écho : ce qui vient d'être entendu reprend ce que Jarvis vient de dire (annulation d'écho imparfaite). */
  isEcho(text) {
    const said = new Set(words(Speaker.said.map((x) => x.text).join(" "))), w = words(text);
    if (!w.length || !said.size) return false;
    return w.filter((x) => said.has(x)).length / w.length >= (w.length >= 4 ? 0.8 : 1);
  },
  fail(r) {                                                                                       // transcription en panne : signalé au plus une fois par minute
    if (!r || Date.now() - this.errAt < 60000) return;
    this.errAt = Date.now(); say(r.error, true);
  },
  speechStarted() {},
  speechEnded() { if (this.wanted && this.followMs) this.open(this.followMs); },                  // suite de conversation sans redire « Jarvis » (désactivée par défaut)
};

/* Niveau d'une prise de parole : moyenne des 30 % de trames les plus fortes. */
function loudness(frames) {
  const v = frames.map((f) => { let e = 0; for (let i = 0; i < f.length; i++) e += f[i] * f[i]; return Math.sqrt(e / f.length); }).sort((a, b) => b - a);
  const n = Math.max(1, Math.floor(v.length * 0.3)); let s = 0;
  for (let i = 0; i < n && i < v.length; i++) s += v[i];
  return v.length ? s / n : 0;
}

/* WAV PCM 16 bits mono 16 kHz (moyenne par blocs : suffisant pour la parole, 3x moins de données à envoyer). */
function encodeWav(frames, rate) {
  const n = frames.reduce((a, f) => a + f.length, 0), all = new Float32Array(n);
  let o = 0; for (const f of frames) { all.set(f, o); o += f.length; }
  const ratio = rate / 16000, m = Math.floor(n / ratio), pcm = new Int16Array(m);
  for (let i = 0; i < m; i++) {
    const a = Math.floor(i * ratio), b = Math.min(n, Math.floor((i + 1) * ratio)); let s = 0;
    for (let k = a; k < b; k++) s += all[k];
    const v = Math.max(-1, Math.min(1, s / Math.max(1, b - a))); pcm[i] = v < 0 ? v * 32768 : v * 32767;
  }
  const buf = new ArrayBuffer(44 + pcm.length * 2), d = new DataView(buf);
  const w = (p, str) => { for (let i = 0; i < str.length; i++) d.setUint8(p + i, str.charCodeAt(i)); };
  w(0, "RIFF"); d.setUint32(4, 36 + pcm.length * 2, true); w(8, "WAVE"); w(12, "fmt "); d.setUint32(16, 16, true); d.setUint16(20, 1, true);
  d.setUint16(22, 1, true); d.setUint32(24, 16000, true); d.setUint32(28, 32000, true); d.setUint16(32, 2, true); d.setUint16(34, 16, true);
  w(36, "data"); d.setUint32(40, pcm.length * 2, true); new Int16Array(buf, 44).set(pcm);
  return buf;
}

function interrupt() {
  if (ctrl) { ctrl.abort(); ctrl = null; }
  reqId++; state.busy = false; state.agent = ""; Ears.drop(); Speaker.stop(); refreshIdleStatus();
}
addEventListener("keydown", (e) => { if (e.key === "Escape") { if (!$("amodal").hidden) $("amodal").hidden = true; else if (!$("cmodal").hidden) closeConnectors(); else if (!$("modal").hidden) closeNote(); else if ($("drawer").classList.contains("open")) toggleDrawer(false); else interrupt(); } });

function greet() { if (!state.booted) { state.booted = true; statusReady.then(() => Speaker.say(state.greeting)); } }   // après /status : la voix du serveur est connue
function unlockAudio() {           // les navigateurs bloquent l'audio avant une interaction : on déverrouille au premier clic
  if (state.unlocked) return;
  state.unlocked = true;
  if (state.hint) { say(""); state.hint = false; }          // la consigne de départ disparaît dès le premier clic
  greet();
  autoListen();
  if (Ears.actx && Ears.actx.state === "suspended") Ears.actx.resume();
}
addEventListener("pointerdown", unlockAudio); addEventListener("keydown", unlockAudio);

/* ───────── orbe : notes = étoiles, liens = arcs ───────── */
Orb.init($("orb"), $("hud"));
Orb.set(GRAPH_DATA.nodes, GRAPH_DATA.links);
Orb.onPick = (id) => { Orb.light([id]); Orb.focus(id); openNote(id); };

/* Niveau audio réel : spectre de l'analyseur pendant que Jarvis parle (ou simulation pour la voix de secours du navigateur). */
(function audioLoop() {
  requestAnimationFrame(audioLoop);
  if (Speaker.actx && Speaker.an && Speaker.items.some((i) => i.state === "sched")) {
    Speaker.an.getByteFrequencyData(Speaker.freq);
    let s = 0; const n = 24; for (let i = 1; i < n; i++) s += Speaker.freq[i]; Orb.setAudio(Math.min(1, s / n / 170), Speaker.freq);
  } else if (Speaker.active()) Orb.setAudio(0.28 + 0.25 * Math.abs(Math.sin(performance.now() / 130)) * Math.abs(Math.sin(performance.now() / 310)), null);
  else Orb.setAudio(0, null);
})();

function openNote(id) {
  const n = NOTES.get(id); if (!n) return;
  $("p-title").textContent = n.label; $("p-body").textContent = n.excerpt || ""; $("modal").hidden = false; $("modal-x").focus();
}
function closeNote() { $("modal").hidden = true; }
$("modal-x").addEventListener("click", closeNote); $("modal").addEventListener("pointerdown", (e) => { if (e.target === $("modal")) closeNote(); });

/* Réponse en une ligne discrète (option du menu) ; un message forcé (erreur, consigne) s'affiche toujours. */
function say(text, force) {
  const a = $("answer"); a.textContent = text; a.title = text;
  a.classList.toggle("vh", !(force || state.showText || state.muted));         // masquée visuellement, jamais retirée du DOM (accessibilité)
}

/* ───────── réseau ───────── */
async function api(path, body, signal) {
  const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}), signal });
  return r.json();
}

/* ───────── réponse : preuve dans l'orbe (la voix est déjà partie pendant la diffusion) ───────── */
function applyAnswer(r) {
  if (r.action === "connect") setTimeout(openConnectors, 900);
  if (r.about_notes && r.nodes && r.nodes.length) {
    Orb.light(r.nodes);
    if (r.nodes.length < 4) Orb.focus(r.nodes[0]);              // ≥ 4 notes : on éclaire le groupe sans voler vers une seule
  }
}

let ctrl = null, reqId = 0;
/* Flux NDJSON de /chat_stream : delta (texte), agent (spécialiste au travail), tool, hint (notes concernées), done. */
async function ask(text) {
  text = (text || "").trim(); if (!text) return;
  if (ctrl) ctrl.abort();                          // une nouvelle demande remplace celle en cours
  Speaker.stop(); Bandeau.clearInfo(); Orb.clear(); Ears.openUntil = 0;
  const my = ++reqId; ctrl = new AbortController();
  state.busy = true; state.agent = ""; setStatus("thinking"); say("…");
  const t0 = performance.now(); let firstAt = null, hinted = false;
  try {
    let res;
    const streamer = new SentenceStreamer();
    if (state.share && /écran|ecran|screen|regarde|look|vois|see|this|ça|ca\b/i.test(text)) {
      res = await askScreen(text, ctrl.signal);
    } else {
      const r = await fetch("/chat_stream", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text }), signal: ctrl.signal });
      if (!r.ok || !r.body) throw new Error("HTTP " + r.status);
      const reader = r.body.getReader(), dec = new TextDecoder(); let buf = "", shown = "";
      for (;;) {
        const { value, done } = await reader.read(); if (done) break;
        buf += dec.decode(value, { stream: true });
        let i;
        while ((i = buf.indexOf("\n")) >= 0) {
          const line = buf.slice(0, i).trim(); buf = buf.slice(i + 1); if (!line) continue;
          let ev; try { ev = JSON.parse(line); } catch (e) { continue; }
          if (my !== reqId) return;
          if (ev.t === "delta") { if (firstAt === null) firstAt = performance.now() - t0; shown += ev.x; say(shown.trim()); streamer.push(ev.x); }
          else if (ev.t === "agent") { state.agent = String(ev.title || ev.name || "").toUpperCase(); refreshIdleStatus(); }
          else if (ev.t === "hint" && !hinted && ev.nodes && ev.nodes.length) { hinted = true; Orb.light(ev.nodes); }      // l'orbe réagit dès la recherche
          else if (ev.t === "done") res = ev;
        }
      }
    }
    if (my !== reqId) return;
    if (!res) throw new Error("réponse incomplète");
    say(res.answer || res.error || "", !!(res.error || res.action === "error" || res.action === "connect"));
    streamer.flush(res.answer);
    applyAnswer(res);
    const tot = performance.now() - t0, who = [...(res.agents || []), ...(res.tools || [])].join(", ");
    $("chip-lat").textContent = `${((firstAt ?? tot) / 1000).toFixed(1)} s · ${(tot / 1000).toFixed(1)} s${who ? " · " + who : ""}`;
  } catch (e) {
    if (e.name === "AbortError") return;
    say("Erreur réseau : " + e.message, true);
  } finally {
    if (my === reqId) { state.busy = false; state.agent = ""; ctrl = null; refreshIdleStatus(); }
  }
}

/* ───────── yeux : partage d'écran ───────── */
async function toggleShare() {
  if (state.share) { stopShare(); return; }
  try {
    const stream = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: false });
    const v = document.createElement("video"); v.srcObject = stream; v.muted = true; await v.play();
    state.share = { stream, video: v };
    stream.getVideoTracks()[0].addEventListener("ended", stopShare);
    $("share-ind").hidden = false; $("m-screen-s").textContent = "ON";
  } catch (e) { say("Partage d'écran refusé ou impossible.", true); }
}
function stopShare() {
  if (state.share) state.share.stream.getTracks().forEach((t) => t.stop());
  state.share = null; $("share-ind").hidden = true; $("m-screen-s").textContent = "OFF";
}
async function askScreen(text, signal) {
  const s = state.share;
  if (!s || s.stream.getVideoTracks()[0].readyState !== "live") { stopShare(); return { answer: "Le partage d'écran est terminé. Je ne réponds pas d'après une image ancienne." }; }
  const v = s.video, w = Math.min(1280, v.videoWidth), h = Math.round(v.videoHeight * (w / v.videoWidth));
  const c = document.createElement("canvas"); c.width = w; c.height = h;
  c.getContext("2d").drawImage(v, 0, 0, w, h);                    // image prise AU MOMENT de la question
  return api("/see", { text, image: c.toDataURL("image/jpeg", 0.8).split(",")[1] }, signal);
}

/* ───────── bandeau bref : rappels, briefing, notifications ; un accord à donner affiche « Valider / Refuser » ───────── */
const Bandeau = {
  cur: null, timer: 0, decided: new Set(),
  info(title, text) {
    if (this.cur && this.cur.approval) return;                       // un accord en attente garde la place
    this.show({ title, text }); this.timer = setTimeout(() => this.hide(), 12000);
  },
  approval(id, text) {
    if (this.decided.has(id) || (this.cur && this.cur.approval === id)) return false;
    this.show({ title: "ACCORD NÉCESSAIRE", n: "#" + id, text, approval: id });
    return true;
  },
  show(c) {
    clearTimeout(this.timer); this.cur = c;
    $("toast-h").textContent = (c.title || "").toUpperCase(); $("toast-n").textContent = c.n || ""; $("toast-t").textContent = c.text || "";
    const b = $("toast-b"); b.textContent = "";
    if (c.approval != null) {
      const btn = (label, cls, ok) => { const x = el("button", { type: "button", className: cls, textContent: label }); x.addEventListener("click", () => this.decide(c.approval, ok)); return x; };
      b.append(btn("Refuser", "ghost", false), btn("Valider", "solid", true));
    }
    $("toast").classList.toggle("ap", c.approval != null); $("toast").hidden = false;
  },
  hide() { clearTimeout(this.timer); this.cur = null; $("toast").hidden = true; },
  clearInfo() { if (this.cur && this.cur.approval == null) this.hide(); },
  /* Accords encore en attente côté serveur : rattrape ceux d'avant le chargement, retire ceux décidés ailleurs (voix, Telegram). */
  sync(pending) {
    if (this.cur && this.cur.approval != null && !pending.some((a) => a.id === this.cur.approval)) this.hide();
    const next = pending.find((a) => !this.decided.has(a.id));
    if (next && !(this.cur && this.cur.approval != null)) this.approval(next.id, next.preview);
  },
  async decide(id, approve) {
    this.decided.add(id); this.hide();
    let r;
    try { r = await api("/approvals/decide", { id, approve }); } catch (e) { r = { answer: "Décision non transmise : serveur injoignable." }; }
    if (r && r.answer) { say(r.answer, true); Speaker.say(r.answer); }
    Agent.poll();
  },
};
async function pollCards() {
  try {
    const r = await (await fetch("/cards?since=" + state.lastCard)).json();
    for (const c of r.cards || []) {
      state.lastCard = Math.max(state.lastCard, c.id);
      if (!state.cardsPrimed) continue;                     // cartes déjà existantes au chargement : on ne les rejoue pas
      const ap = (c.actions || []).find((a) => a && a.approval != null);
      if (ap) { if (Bandeau.approval(ap.approval, c.text) && !state.busy && !Speaker.active()) Speaker.say("Monsieur, j'ai besoin de votre accord."); continue; }
      if (c.silent) continue;
      Bandeau.info(c.title, c.text); Speaker.say(c.text);
    }
    state.cardsPrimed = true;
  } catch (e) {}
}

/* ───────── réglages de l'écoute et état du serveur ───────── */
let VOICE = {};
async function refreshVoice() {
  try { VOICE = await (await fetch("/voice")).json(); Ears.configure(VOICE); } catch (e) { return; }
  // Son autorisé sans clic (fenêtre Jarvis dédiée) : on déverrouille tout de suite.
  try { const probe = new AudioContext(); if (probe.state === "running") { state.unlocked = true; greet(); } probe.close(); } catch (e) {}
  autoListen();
}
/* Écoute permanente : micro ouvert dès que possible, réponse seulement à « Jarvis… ». */
async function autoListen() {
  if (!VOICE.always_listen || Ears.wanted) return;
  let granted = false;
  try { granted = (await navigator.permissions.query({ name: "microphone" })).state === "granted"; } catch (e) {}
  if (!granted && !state.unlocked) return;                 // première fois : on attend un clic (Chrome demandera l'autorisation une seule fois)
  await Ears.start();
  if (Ears.actx && Ears.actx.state === "suspended") Ears.actx.resume();
}
/* Voix du serveur (edge-tts, inchangée) sauf si le serveur dit explicitement de prendre celle du navigateur. */
function serverVoice(t) { return typeof t === "string" ? ["edge", "elevenlabs", "piper"].includes(t) : t !== false; }
async function refreshStatus() {
  try {
    const s = await (await fetch("/status")).json();
    state.offline = false;
    state.lang = s.lang || state.lang; state.greeting = s.greeting || state.greeting; Speaker.useServer = serverVoice(s.tts);
    $("chip-notes").textContent = s.notes != null ? s.notes + " notes" : "—";
    $("btn-google").hidden = !(s.google_configured && !s.google_connected);
    $("btn-outlook").hidden = !(s.outlook_configured && !s.outlook_connected);
    $("k-brain").textContent = s.brain_key ? "AUTOMATIQUE" : "ABSENT";
    $("k-google").textContent = s.google_connected ? "CONNECTÉ" : s.google_configured ? "À CONNECTER" : "NON CONFIGURÉ";
    $("k-outlook").textContent = s.outlook_connected ? "CONNECTÉ" : s.outlook_configured ? "À CONNECTER" : "NON CONFIGURÉ";
    $("k-tg").textContent = s.paired ? "APPAIRÉ" : s.telegram ? "À APPAIRER" : "NON CONFIGURÉ";
    if (s.brain_error && !state.busy && !$("answer").textContent) say(s.brain_error, true);
  } catch (e) { state.offline = true; }
  refreshIdleStatus();
}

/* ───────── menu (caché par défaut) et commandes ───────── */
function toggleDrawer(open) {
  const d = $("drawer"), o = open ?? !d.classList.contains("open");
  if (o) { d.hidden = false; requestAnimationFrame(() => d.classList.add("open")); $("btn-close").focus(); } else { d.classList.remove("open"); setTimeout(() => { if (!d.classList.contains("open")) d.hidden = true; }, 350); $("btn-menu").focus(); }
  $("btn-menu").setAttribute("aria-expanded", String(o));
}
$("btn-menu").addEventListener("click", () => toggleDrawer()); $("btn-close").addEventListener("click", () => toggleDrawer(false));
$("m-mute").addEventListener("click", () => { state.muted = !state.muted; if (state.muted) Speaker.stop(); $("m-mute-s").textContent = state.muted ? "COUPÉE" : "ACTIVE"; });
$("m-mute-s").textContent = state.muted ? "COUPÉE" : "ACTIVE";
$("m-text").addEventListener("click", () => { state.showText = !state.showText; try { localStorage.setItem("jarvis-text", state.showText ? "1" : "0"); } catch (e) {} $("m-text-s").textContent = state.showText ? "AFFICHÉ" : "MASQUÉ"; $("answer").classList.toggle("vh", !(state.showText || state.muted) && !!$("answer").textContent); });
$("m-text-s").textContent = state.showText ? "AFFICHÉ" : "MASQUÉ";
$("m-stop").addEventListener("click", interrupt); $("btn-stop").addEventListener("click", interrupt);
$("m-know").addEventListener("click", () => { toggleDrawer(false); ask("Que sais-tu de moi ?"); });
$("m-journal").addEventListener("click", () => { toggleDrawer(false); ask("Fais le journal du jour"); });
$("m-forget").addEventListener("click", () => { toggleDrawer(false); ask("Oublie la conversation"); });
$("m-reload").addEventListener("click", () => location.reload());
$("btn-screen").addEventListener("click", toggleShare);
$("btn-google").addEventListener("click", () => (location.href = "/oauth/start"));
$("btn-outlook").addEventListener("click", () => (location.href = "/oauth/ms_start"));
$("btn-mic").addEventListener("click", () => Ears.toggle());
$("m-conn").addEventListener("click", () => { toggleDrawer(false); openConnectors(); });
$("m-outlook").addEventListener("click", () => { toggleDrawer(false); openConnectors("outlook"); });
$("m-google").addEventListener("click", () => { toggleDrawer(false); openConnectors("google"); });
$("m-icloud").addEventListener("click", () => { toggleDrawer(false); openConnectors("icloud"); });
$("cmodal-x").addEventListener("click", closeConnectors); $("cmodal").addEventListener("pointerdown", (e) => { if (e.target === $("cmodal")) closeConnectors(); });

/* clavier : le champ de texte n'apparaît que sur demande (icône clavier, ou dès qu'on tape) */
function showBar(show) { $("bar").hidden = !show; $("btn-kbd").setAttribute("aria-pressed", String(show)); if (show) $("q").focus(); }
$("btn-kbd").addEventListener("click", () => showBar($("bar").hidden));
addEventListener("keydown", (e) => { if ($("bar").hidden && !e.ctrlKey && !e.metaKey && !e.altKey && e.key.length === 1 && document.activeElement === document.body) showBar(true); });
$("bar").addEventListener("submit", (e) => { e.preventDefault(); const v = $("q").value; $("q").value = ""; ask(v); });

const statusReady = refreshStatus();
refreshVoice(); pollCards(); setInterval(pollCards, 4000); setInterval(refreshStatus, 15000);
say(state.muted ? "Onglet muet." : "Cliquez n'importe où pour activer la voix.", true);
state.hint = !state.muted;

/* ───────── connecteurs : saisir, tester, retirer ses clés (jamais renvoyées par le serveur, seulement masquées) ───────── */
const CONN_ORDER = ["brain", "voice", "google", "outlook", "icloud", "telegram"];
const CONN_LABELS = { brain: "CERVEAU (MODÈLES GRATUITS)", voice: "VOIX", google: "GOOGLE : AGENDA ET MAILS", outlook: "OUTLOOK : AGENDA ET MAILS", icloud: "ICLOUD : AGENDA APPLE", telegram: "TELEGRAM" };
const CONN_SHORT = { brain: "CERVEAU", voice: "VOIX", google: "GOOGLE", outlook: "OUTLOOK", icloud: "ICLOUD", telegram: "TELEGRAM" };
let connState = null;
function el(tag, props, ...kids) { const e = document.createElement(tag); Object.assign(e, props || {}); kids.forEach((k) => k != null && e.append(k)); return e; }
function field(label, id, opts = {}) {
  const inp = opts.select ? el("select", { id }) : el("input", { id, type: opts.secret ? "password" : "text", placeholder: opts.placeholder || "", autocomplete: "off", spellcheck: false });
  if (opts.select) opts.select.forEach(([v, t]) => inp.append(el("option", { value: v, textContent: t })));
  return el("div", { className: "fld" }, el("label", { htmlFor: id, textContent: label }), inp);
}
function card(key, ok, statusText, intro, link) {
  const c = el("section", { className: "cn" + (ok ? " ok" : "") });
  c.append(el("div", { className: "hd" }, el("i", { className: "dot" }), el("b", { textContent: CONN_LABELS[key] }), el("span", { className: "st", textContent: statusText })));
  const p = el("p", { textContent: intro + " " }); if (link) p.append(el("a", { href: link.url, target: "_blank", rel: "noopener noreferrer", textContent: link.text })); c.append(p);
  return c;
}
function actions(c, key, getFields, extra) {
  const msg = el("span", { className: "msg" }), row = el("div", { className: "acts" });
  const btn = (t, cls, fn) => { const b = el("button", { type: "button", textContent: t, className: cls || "" }); b.addEventListener("click", async () => { b.disabled = true; msg.className = "msg"; msg.textContent = "…"; try { await fn(msg); } catch (e) { msg.className = "msg bad"; msg.textContent = "Erreur : " + e.message; } b.disabled = false; }); return b; };
  row.append(btn("TESTER", "", async () => { const r = await api("/connectors/test", { name: key, fields: getFields() }); msg.className = "msg " + (r.ok ? "good" : "bad"); msg.textContent = r.detail; }));
  row.append(btn("ENREGISTRER", "", async () => { const r = await api("/connectors/save", { name: key, fields: getFields() }); if (!r.ok) { msg.className = "msg bad"; msg.textContent = r.detail; return; } connState = r.state; renderConnectors(key, "Enregistré."); refreshStatus(); }));
  if (key !== "brain") row.append(btn("RETIRER", "danger", async () => { if (!confirm("Retirer ces identifiants de Jarvis ?")) return; const r = await api("/connectors/clear", { name: key }); if (r.ok) { connState = r.state; renderConnectors(key, "Retiré."); refreshStatus(); } else { msg.className = "msg bad"; msg.textContent = r.detail; } }));
  (extra && extra.buttons || []).forEach((b) => row.append(btn(b.label, "", b.fn)));
  row.append(msg); c.append(row);
}
function renderConnectors(keep, note) {
  const s = connState, list = $("c-list"); list.textContent = "";
  // 1. cerveau : seulement les clés des fournisseurs gratuits ; le modèle est choisi automatiquement à chaque demande
  const b = s.brain || {}, provs = b.providers || [];
  const cb = card("brain", b.configured, b.configured ? "ACTIF" : "À CONFIGURER", "Collez la clé d'un fournisseur gratuit (Groq suffit). Jarvis choisit seul le modèle adapté à chaque demande et bascule sur un autre en cas de quota.", null);
  cb.append(el("div", { className: "kv" }, el("span", { textContent: "Modèles" }), el("b", { textContent: "AUTOMATIQUE" })));
  cb.append(field("Fournisseur", "b-prov", { select: provs.map((p) => [p.id, p.label + (p.configured ? "  ✓" : "") + (p.note ? " — " + p.note : "")]) }));
  cb.append(field("Clé API", "b-key", { secret: true }));
  const link = el("p", {}), a = el("a", { target: "_blank", rel: "noopener noreferrer" }); link.append("Obtenir une clé : ", a); cb.append(link);
  const provSel = cb.querySelector("#b-prov"), keyInp = cb.querySelector("#b-key");
  const sync = () => {
    const p = provs.find((x) => x.id === provSel.value); if (!p) return;
    link.hidden = !p.url; a.href = p.url || "#"; a.textContent = p.url || "";
    keyInp.placeholder = !p.needs_key ? "aucune clé nécessaire" : p.configured ? p.mask + " (vide = conserver)" : "coller la clé"; keyInp.disabled = !p.needs_key;
  };
  provSel.value = provs.some((p) => p.id === b.provider) ? b.provider : provs.length ? provs[0].id : ""; provSel.addEventListener("change", sync); sync();
  actions(cb, "brain", () => ({ provider: provSel.value, api_key: keyInp.value }));
  list.append(cb);
  // 2. voix
  const v = s.voice, cv = card("voice", v.provider === "elevenlabs" && v.configured, v.provider === "elevenlabs" ? (v.configured ? "ELEVENLABS ACTIF" : "CLÉ ABSENTE") : v.provider === "edge" ? "VOIX GRATUITE (EDGE)" : "VOIX DU NAVIGATEUR", "La voix gratuite marche sans rien. ElevenLabs est la plus naturelle (quota gratuit limité).", { url: v.url, text: "Obtenir une clé ElevenLabs" });
  cv.append(field("Mode", "v-prov", { select: [["edge", "Gratuite (Microsoft Edge)"], ["elevenlabs", "ElevenLabs (la plus naturelle)"], ["browser", "Navigateur (locale, basique)"]] }));
  cv.append(field("Clé ElevenLabs", "v-key", { secret: true, placeholder: v.configured ? v.mask + " (vide = conserver)" : "coller la clé" }));
  cv.append(field("Voix", "v-voice", { select: Object.entries(v.voices || {}).map(([n, id]) => [id, n + (n === "George" ? " — chaleureux" : n === "Daniel" ? " — grave, solennel" : " — profond")]) }));
  cv.querySelector("#v-prov").value = v.provider; if (v.voice_id) cv.querySelector("#v-voice").value = v.voice_id;
  actions(cv, "voice", () => ({ provider: cv.querySelector("#v-prov").value, api_key: cv.querySelector("#v-key").value, voice_id: cv.querySelector("#v-voice").value })); list.append(cv);
  // 3. google
  const g = s.google, cg = card("google", g.connected, g.connected ? "CONNECTÉ" : g.configured ? "IDENTIFIANTS ENREGISTRÉS" : "À CONFIGURER", "Agenda et mails (envoi seulement après votre accord). Créez un client OAuth « Application Web » avec la redirection " + g.redirect + " :", { url: g.url, text: "Console Google Cloud" });
  cg.append(field("Client ID", "g-id", { secret: true, placeholder: g.configured ? g.client_id_mask + " (vide = conserver)" : "….apps.googleusercontent.com" })); cg.append(field("Client secret", "g-sec", { secret: true, placeholder: g.configured ? g.secret_mask + " (vide = conserver)" : "coller le secret" }));
  actions(cg, "google", () => ({ client_id: cg.querySelector("#g-id").value, client_secret: cg.querySelector("#g-sec").value }), { buttons: [{ label: "CONNECTER GOOGLE", fn: async (m) => { if (!g.configured) { m.className = "msg bad"; m.textContent = "Enregistrez d'abord les identifiants."; return; } location.href = "/oauth/start"; } }] }); list.append(cg);
  // 4. outlook (Microsoft Graph)
  const o = s.outlook, co = card("outlook", o.connected, o.connected ? "CONNECTÉ" : o.configured ? "IDENTIFIANT ENREGISTRÉ" : "À CONFIGURER",
    "Agenda et mails Outlook / Microsoft 365 (envoi seulement après votre accord). Gratuit : dans Azure, « Nouvelle inscription », comptes « dans n'importe quel annuaire et comptes Microsoft personnels », type « Client public / natif », redirection " + o.redirect + ". Copiez ensuite « ID d'application (client) » :", { url: o.url, text: "Créer l'application Microsoft" });
  co.append(field("ID d'application", "o-id", { secret: true, placeholder: o.configured ? o.client_id_mask + " (vide = conserver)" : "12345678-abcd-…" }));
  actions(co, "outlook", () => ({ client_id: co.querySelector("#o-id").value }), { buttons: [{ label: "CONNECTER OUTLOOK", fn: async (m) => { if (!o.configured) { m.className = "msg bad"; m.textContent = "Enregistrez d'abord l'identifiant."; return; } location.href = "/oauth/ms_start"; } }] }); list.append(co);
  // 5. iCloud (agenda Apple, CalDAV)
  const ic = s.icloud, ci = card("icloud", ic.configured, ic.configured ? "CONNECTÉ · " + ic.apple_id : "À CONFIGURER",
    "Agenda Apple (iCloud) : lire, ajouter, déplacer. Créez un MOT DE PASSE POUR APP (jamais votre mot de passe Apple) : account.apple.com → Connexion et sécurité → Mots de passe pour app → +.", { url: ic.url, text: "Ouvrir account.apple.com" });
  ci.append(field("Identifiant Apple (e-mail)", "i-id", { placeholder: ic.apple_id || "vous@icloud.com" }));
  ci.append(field("Mot de passe pour app", "i-pw", { secret: true, placeholder: ic.configured ? ic.mask + " (vide = conserver)" : "abcd-efgh-ijkl-mnop" }));
  ci.append(field("Agenda par défaut (facultatif)", "i-cal", { placeholder: ic.calendar || "le premier agenda" }));
  actions(ci, "icloud", () => ({ apple_id: ci.querySelector("#i-id").value, app_password: ci.querySelector("#i-pw").value, calendar: ci.querySelector("#i-cal").value || null })); list.append(ci);
  // 6. telegram
  const t = s.telegram, ct = card("telegram", t.paired, t.paired ? "APPAIRÉ" : t.configured ? "BOT ENREGISTRÉ · À APPAIRER" : "À CONFIGURER", "Discutez avec Jarvis depuis votre téléphone. Créez un bot avec @BotFather et collez son jeton.", { url: t.url, text: "Ouvrir @BotFather" });
  ct.append(field("Jeton du bot", "t-tok", { secret: true, placeholder: t.configured ? t.mask + " (vide = conserver)" : "123456789:AAE…" }));
  actions(ct, "telegram", () => ({ token: ct.querySelector("#t-tok").value }), { buttons: [{ label: "CODE D'APPAIRAGE", fn: async (m) => { const r = await api("/connectors/pair", {}); m.className = "msg " + (r.ok ? "good" : "bad"); m.textContent = r.ok ? "Code : " + r.code + " — " + r.detail : r.detail; } }] }); list.append(ct);
  if (note && keep) { const c = [...list.children][CONN_ORDER.indexOf(keep)]; const m = c && c.querySelector(".msg"); if (m) { m.className = "msg good"; m.textContent = note; } }
}
async function openConnectors(target) {
  connState = await (await fetch("/connectors")).json(); renderConnectors(); $("cmodal").hidden = false;
  const tabs = $("c-tabs"); tabs.textContent = "";
  CONN_ORDER.forEach((k, i) => { const b = el("button", { type: "button", textContent: CONN_SHORT[k] }); b.addEventListener("click", () => { $("c-list").children[i].scrollIntoView({ behavior: "smooth", block: "start" }); tabs.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b)); }); tabs.append(b); });
  if (target) { const i = CONN_ORDER.indexOf(target); if (i >= 0) setTimeout(() => { $("c-list").children[i].scrollIntoView({ block: "start" }); tabs.children[i].classList.add("on"); }, 60); } else $("cmodal-x").focus();
}
function closeConnectors() { $("cmodal").hidden = true; }
/* premier lancement : pas de cerveau -> on ouvre les connecteurs directement */
setTimeout(async () => { try { const s = await (await fetch("/status")).json(); if (!s.brain_key) { say("Aucun cerveau connecté. Collez la clé d'un fournisseur gratuit pour commencer.", true); openConnectors(); } } catch (e) {} }, 1200);

/* ───────── agent : tâches, système, arrêt d'urgence (les accords passent par le bandeau) ───────── */
const Agent = {
  data: { tasks: [], approvals: [], stopped: false },
  LAB: { pending: "EN ATTENTE", planning: "PLANIFICATION", running: "EN COURS", waiting_approval: "ATTEND VOTRE ACCORD", waiting_children: "SOUS-TÂCHES",
         waiting_user: "ATTEND VOTRE RÉPONSE", done: "TERMINÉE", failed: "ÉCHEC", cancelled: "ANNULÉE" },
  async poll() {
    try { this.data = await (await fetch("/tasks")).json(); } catch (e) { return; }
    const tasks = this.data.tasks || [], approvals = this.data.approvals || [];
    const n = approvals.length + tasks.filter((t) => t.status === "waiting_user").length;
    $("badge").hidden = !n; $("badge").textContent = String(n);
    $("m-tasks-s").textContent = n ? `${n} EN ATTENTE` : "›";
    $("m-stopall").classList.toggle("on", !!this.data.stopped);
    $("m-stopall-l").textContent = this.data.stopped ? "Arrêt d'urgence ACTIF : reprendre" : "Arrêt d'urgence : stop tout";
    $("m-stopall-s").textContent = this.data.stopped ? "REPRENDRE" : "STOP";
    Bandeau.sync(approvals);
    if (!$("amodal").hidden && $("a-title").textContent === "TÂCHES") this.renderTasks(true);
  },
  async renderTasks(soft) {
    const box = $("a-body"); if (!soft) box.textContent = "Chargement…";
    const tasks = this.data.tasks || [], frag = document.createDocumentFragment();
    const form = el("form", { className: "newtask" }, el("input", { id: "nt", placeholder: "Nouvelle tâche de fond (ex. résume mes notes de la semaine et range-les)…", "aria-label": "Nouvelle tâche" }),
      el("button", { className: "mini", type: "submit", textContent: "LANCER" }));
    form.addEventListener("submit", async (e) => { e.preventDefault(); const g = $("nt").value.trim(); if (!g) return; $("nt").value = ""; await api("/tasks/new", { goal: g }); setTimeout(() => this.poll(), 400); });
    if (!soft || !box.querySelector(".newtask")) frag.append(form);
    const list = el("div", { id: "tlist" });
    const active = tasks.filter((t) => !["done", "failed", "cancelled"].includes(t.status)), past = tasks.filter((t) => ["done", "failed", "cancelled"].includes(t.status)).slice(0, 8);
    list.append(el("div", { className: "sec", textContent: `EN COURS (${active.length})` }));
    if (!active.length) list.append(el("p", { className: "lv", textContent: "Aucune tâche en cours." }));
    for (const t of active) list.append(await this.taskEl(t, true));
    try {
      const sk = (await (await fetch("/skills")).json()).pending || [];
      if (sk.length) {
        list.append(el("div", { className: "sec", textContent: `COMPÉTENCES PROPOSÉES PAR JARVIS (${sk.length})` }));
        for (const m of sk) {
          const ok = m.tests && m.tests.ok, w = el("div", { className: "task" }, el("div", { className: "th" }, el("span", { textContent: `${m.name} · ${m.description}` }),
            el("span", { className: "st " + (ok ? "done" : "failed"), textContent: ok ? "TESTS OK" : "TESTS KO" })), el("pre", { className: "res", textContent: (m.diff || "").slice(0, 4000) }));
          const acts = el("div", { className: "acts" }), yes = el("button", { className: "mini", type: "button", textContent: "ACTIVER" }), no = el("button", { className: "mini", type: "button", textContent: "REJETER" });
          yes.disabled = !ok;
          yes.addEventListener("click", async () => { const r = await api("/skills/decide", { name: m.name, approve: true }); say(r.answer, true); this.renderTasks(true); });
          no.addEventListener("click", async () => { const r = await api("/skills/decide", { name: m.name, approve: false }); say(r.answer, true); this.renderTasks(true); });
          acts.append(yes, no); w.append(acts); list.append(w);
        }
      }
    } catch (e) {}
    list.append(el("div", { className: "sec", textContent: "RÉCENTES" }));
    for (const t of past) list.append(await this.taskEl(t, false));
    if (soft && box.querySelector("#tlist")) { box.querySelector("#tlist").replaceWith(list); return; }
    box.textContent = ""; frag.append(list); box.append(frag);
  },
  async taskEl(t, detail) {
    const wrap = el("div", { className: "task" }, el("div", { className: "th" }, el("span", { textContent: `n° ${t.id} · ${t.goal}` }), el("span", { className: "st " + t.status, textContent: this.LAB[t.status] || t.status })));
    if (detail) {
      try {
        const x = await (await fetch("/tasks/" + t.id)).json();
        const ol = el("ol"); for (const s of x.steps || []) ol.append(el("li", { className: s.status, textContent: `${s.title}${s.tool ? " · " + s.tool : ""}` }));
        if (ol.children.length) wrap.append(ol);
      } catch (e) {}
      const acts = el("div", { className: "acts" });
      if (t.status === "waiting_user") {
        const inp = el("input", { placeholder: "Votre réponse…", className: "mini", style: "flex:1;text-transform:none;letter-spacing:0" });
        const b = el("button", { className: "mini", type: "button", textContent: "RÉPONDRE" });
        b.addEventListener("click", async () => { if (!inp.value.trim()) return; await api("/chat", { text: `réponse ${t.id} : ${inp.value.trim()}` }); this.poll(); });
        acts.append(inp, b);
      }
      const c = el("button", { className: "mini", type: "button", textContent: "ANNULER" });
      c.addEventListener("click", async () => { await api("/tasks/cancel", { id: t.id }); this.poll(); });
      acts.append(c); wrap.append(acts);
    } else if (t.result || t.error) wrap.append(el("div", { className: "res", textContent: (t.result || t.error || "").slice(0, 400) }));
    return wrap;
  },
  async renderSystem() {
    const box = $("a-body"); box.textContent = "Chargement…";
    let s; try { s = await (await fetch("/system")).json(); } catch (e) { box.textContent = "Système injoignable."; return; }
    box.textContent = "";
    const kv = (k, v) => el("div", { className: "kv" }, el("span", { textContent: k }), el("b", { textContent: v }));
    box.append(el("div", { className: "sec", textContent: "DAEMON" }), el("div", { className: "grid2" },
      kv("Arrêt d'urgence", s.stopped ? "ACTIF" : "non"), kv("En service depuis", Math.round((s.uptime_s || 0) / 60) + " min"), kv("Tâches actives", `${s.busy ?? 0} / ${s.workers ?? 0}`),
      kv("Journal d'audit", s.audit_ok ? `intègre (${s.audit_rows})` : "ALTÉRÉ")));
    box.append(el("div", { className: "sec", textContent: "QUOTAS DU JOUR" }));
    const usage = s.usage || [], g = el("div", { className: "grid2" });
    (usage.length ? usage : [{ provider: "aucun appel", calls: 0, errors: 0 }]).forEach((u) => g.append(kv(u.provider, `${u.calls} appels · ${u.errors} err.`))); box.append(g);
    box.append(el("div", { className: "sec", textContent: "CONNECTEURS (DERNIER TEST RÉEL)" }));
    const lv = el("div", { className: "grid2" });
    for (const [k, v] of Object.entries(s.live || {})) { const cls = v.status === "RÉEL OK" ? "ok" : v.status === "RÉEL ÉCHEC" ? "ko" : "na"; lv.append(el("div", { className: "lv" }, el("b", { className: cls, textContent: v.status }), " " + k)); }
    box.append(lv);
    box.append(el("div", { className: "sec", textContent: "DERNIÈRES ERREURS" }));
    const errors = s.errors || [];
    if (!errors.length) box.append(el("p", { className: "lv", textContent: "Aucune." }));
    for (const e of errors) box.append(el("p", { className: "lv", textContent: `${new Date(e.ts * 1000).toLocaleTimeString("fr-FR")} · ${e.action} · ${e.tool || ""} ${e.detail || ""}`.slice(0, 220) }));
    const tools = s.tools || [];
    box.append(el("div", { className: "sec", textContent: `OUTILS (${tools.length})` }));
    const tg = el("div", { className: "grid2" }); tools.forEach((t) => tg.append(kv(t.name, t.level))); box.append(tg);
  },
  open(which) { toggleDrawer(false); $("a-title").textContent = which === "system" ? "SYSTÈME" : "TÂCHES"; $("amodal").hidden = false; which === "system" ? this.renderSystem() : this.renderTasks(false); },
};
$("m-tasks").addEventListener("click", () => Agent.open("tasks"));
$("m-system").addEventListener("click", () => Agent.open("system"));
$("amodal-x").addEventListener("click", () => { $("amodal").hidden = true; });
$("m-stopall").addEventListener("click", async () => { await api(Agent.data.stopped ? "/resume_all" : "/stop_all", {}); Agent.poll(); });
Agent.poll(); setInterval(() => Agent.poll(), 4000);
