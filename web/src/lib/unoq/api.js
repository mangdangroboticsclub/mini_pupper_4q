export async function apiJson(path, {
  method = "GET",
  body,
  headers = {},
  fetchImpl = globalThis.fetch,
} = {}) {
  const init = { method, headers: { ...headers }, cache: "no-store" };
  if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  const response = await fetchImpl(path, init);
  const payload = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(payload?.error || `HTTP ${response.status}`);
  }
  return payload;
}

export function photoUrl(name, download = false) {
  if (!/^photo_[0-9_]+\.jpg$/.test(name)) throw new Error("invalid photo name");
  return `/v1/camera/photos/${name}${download ? "?download=1" : ""}`;
}

export function floatChunksToPcm16(chunks, inputRate, outputRate = 16000) {
  const length = chunks.reduce((total, chunk) => total + chunk.length, 0);
  const samples = new Float32Array(length);
  let offset = 0;
  for (const chunk of chunks) {
    samples.set(chunk, offset);
    offset += chunk.length;
  }
  const outputLength = Math.floor(length * outputRate / inputRate);
  const pcm = new Int16Array(outputLength);
  for (let i = 0; i < outputLength; i++) {
    const sample = samples[Math.min(length - 1, Math.floor(i * inputRate / outputRate))] || 0;
    pcm[i] = Math.max(-32768, Math.min(32767, Math.round(sample * 32767)));
  }
  return pcm;
}

export async function sendPttAudio(pcm, fetchImpl = globalThis.fetch) {
  const response = await fetchImpl("/v1/voice/ptt", {
    method: "POST",
    headers: { "Content-Type": "application/octet-stream" },
    body: pcm.buffer,
  });
  const payload = await response.json().catch(() => null);
  if (!response.ok) throw new Error(payload?.error || `HTTP ${response.status}`);
  return payload;
}
