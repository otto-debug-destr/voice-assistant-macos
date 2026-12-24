/* Jarvis : capture micro dans le thread audio. Regroupe les échantillons en trames de 20 ms et les envoie au thread principal
   (qui fait la détection de parole et l'envoi au serveur pour transcription LOCALE). */
class Tap extends AudioWorkletProcessor {
  constructor() { super(); this.n = Math.round(sampleRate * 0.02); this.buf = new Float32Array(this.n); this.i = 0; }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (ch) {
      for (let k = 0; k < ch.length; k++) {
        this.buf[this.i++] = ch[k];
        if (this.i === this.n) { this.port.postMessage(this.buf.slice(0)); this.i = 0; }
      }
    }
    return true;
  }
}
registerProcessor("jarvis-tap", Tap);
