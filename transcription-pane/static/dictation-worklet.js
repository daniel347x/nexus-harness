// 🎙's capture (dictation.js loads it with audioWorklet.addModule): the microphone's samples on the audio thread, mixed to
// mono, brought down to 16 kHz by averaging each output sample's share of the input (a box filter, enough for speech),
// as 16-bit PCM, posted to the page a quarter of a second at a time. The page's own work (a long conversation drawing,
// a scroll) cannot drop samples here: they wait in the port until the page reads them. The microphone stays open
// between recordings (one stream per page session), so the node starts paused and records only between 'resume' and
// 'pause'; a flush ({type: 'flush', id}) posts what is buffered, then {type: 'done', id} with that same id, which is
// where one chunk ends and the next begins, with no gap.
// The first message names the rate actually recorded (the input's own when it is already 16 kHz or less).
class OpcDictationCapture extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const wanted = options?.processorOptions?.rate || 16000;
    this.rate = sampleRate > wanted ? wanted : sampleRate;
    this.step = sampleRate / this.rate;   // input samples per output sample (1 when no resampling)
    this.buffer = new Int16Array(Math.round(this.rate / 4));
    this.reset(); this.on = false;
    this.port.postMessage({ rate: this.rate });
    this.port.onmessage = event => {
      const data = event.data;
      if (data === 'resume') { this.reset(); this.on = true; }
      else if (data === 'pause') { this.on = false; this.reset(); }
      else if (data === 'flush' || (data && typeof data === 'object' && data.type === 'flush')) {
        this.post(); this.port.postMessage({ type: 'done', id: data?.id });
      }
    };
  }
  reset() { this.edge = this.step; this.index = 0; this.sum = 0; this.count = 0; this.filled = 0; }
  post() {
    if (!this.filled) return;
    const chunk = this.buffer.slice(0, this.filled); this.filled = 0;
    this.port.postMessage(chunk, [chunk.buffer]);
  }
  process(inputs) {
    const input = inputs[0];
    if (!this.on || !input || !input.length || !input[0]) return true;
    const channels = input.length, frames = input[0].length;
    for (let i = 0; i < frames; i++) {
      let value = 0;
      for (let c = 0; c < channels; c++) value += input[c][i];
      this.sum += value / channels; this.count++; this.index++;
      if (this.index >= this.edge) {
        const sample = Math.max(-1, Math.min(1, this.sum / this.count));
        this.buffer[this.filled++] = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
        this.sum = 0; this.count = 0; this.edge += this.step;
        if (this.filled === this.buffer.length) this.post();
      }
    }
    return true;
  }
}
registerProcessor('opc-dictation-capture', OpcDictationCapture);
