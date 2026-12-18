// Hash in bounded 1 MiB slices. The protocol fixes the chunk size on both ends.
const CHUNK = 1024 * 1024;
const endpoint = "/api/wici/transfer/uploads";
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));

async function send(path, method, body) {
  const response = await fetch(endpoint + path, {
    method, body, redirect: "error", mode: "same-origin",
    headers: {"X-WiCi-Upload": "1"},
    signal: AbortSignal.timeout(60000),
  });
  if (!response.ok) {
    const error = new Error(response.status === 507 ? "Box storage is low. Free space and retry" : response.status === 400 ? "Check image type or contents" : "Upload failed (" + response.status + ")");
    error.permanent = response.status === 507 || (response.status < 500 && response.status !== 409);
    throw error;
  }
  return response.json();
}

export async function upload(file, progress, request = send, sleep = wait) {
  if (!file.size || file.size > 512 * CHUNK || !/\.(png|jpe?g|webp|bmp)$/i.test(file.name))
    throw new Error("Choose a PNG, JPEG, WebP or BMP up to 512 MiB");
  const hashes = [];
  for (let pos = 0; pos < file.size; pos += CHUNK) {
    progress("Checking " + Math.floor(100 * pos / file.size) + "%");
    const data = await file.slice(pos, pos + CHUNK).arrayBuffer();
    const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", data));
    hashes.push(Array.from(hash, b => b.toString(16).padStart(2, "0")).join(""));
  }
  const meta = JSON.stringify({name: file.name, size: file.size, hashes});
  for (let retry = 0; ; retry++) {
    try {
      let state = await request("", "POST", meta);
      while (!state.image) {
        const {offset, key} = state;
        if (!Number.isSafeInteger(offset) || offset < 0 || offset >= file.size || offset % CHUNK ||
            !/^[a-f0-9]{64}$/.test(key)) throw new Error("Invalid server response");
        progress("Uploading " + Math.floor(100 * offset / file.size) + "%");
        const end = Math.min(offset + CHUNK, file.size);
        state = await request("/" + key + "/" + offset, "PUT", file.slice(offset, end));
        if (state.key !== key || state.offset !== end) throw new Error("Unexpected upload offset");
      }
      if (state.offset !== file.size || state.image !== file.name + " [" + state.key + "]")
        throw new Error("Unexpected image identity");
      return state;
    } catch (error) {
      if (error.permanent || retry >= 3) throw error;
      progress("Reconnecting…");
      await sleep(1000 * 2 ** retry);
    }
  }
}
