class Microphone extends AudioWorkletProcessor {
  constructor() {
    super();
    this.samples = new Float32Array(Math.round(sampleRate * 0.08));
    this.length = 0;
  }

  process(inputs) {
    for (const sample of inputs[0][0] ?? []) {
      this.samples[this.length++] = sample;
      if (this.length === this.samples.length) {
        this.sendBatch();
        this.length = 0;
      }
    }
    return true;
  }

  sendBatch() {
    const pcm = new Int16Array(1280); // 80 ms at 16 kHz
    const step = this.samples.length / pcm.length;
    for (let i = 0; i < pcm.length; i++) {
      const position = i * step;
      const left = Math.floor(position);
      const right = Math.min(left + 1, this.samples.length - 1);
      const sample = this.samples[left] + (this.samples[right] - this.samples[left]) * (position - left);
      pcm[i] = Math.max(-32768, Math.min(32767, Math.round(sample * 32768)));
    }
    this.port.postMessage(pcm.buffer, [pcm.buffer]);
  }
}

registerProcessor("microphone", Microphone);
