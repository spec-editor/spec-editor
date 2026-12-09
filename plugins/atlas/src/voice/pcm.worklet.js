// Loaded by AudioWorklet, not the main thread. Never retains a full recording.
class PcmCapture extends AudioWorkletProcessor {
  process(inputs) {
    const channels=inputs[0];
    if(channels?.length){
      const mono=new Float32Array(channels[0].length);
      for(const channel of channels)for(let i=0;i<mono.length;i++)mono[i]+=channel[i]/channels.length;
      this.port.postMessage(mono,[mono.buffer]);
    }
    return true;
  }
}
registerProcessor('viz-pcm',PcmCapture);
