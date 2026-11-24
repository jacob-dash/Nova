// Runs on the audio thread: hands raw microphone samples to the page.
// Any message from the page means the mic was switched off: the tap then lets
// itself be collected instead of running on for as long as the page is open.
class MicTap extends AudioWorkletProcessor {
  constructor() {
    super();
    this.done = false;
    this.port.onmessage = () => { this.done = true; };
  }

  process(inputs) {
    if (this.done) return false;
    const channel = inputs[0][0];
    if (channel) this.port.postMessage(channel.slice());
    return true;
  }
}
registerProcessor('mic-tap', MicTap);
