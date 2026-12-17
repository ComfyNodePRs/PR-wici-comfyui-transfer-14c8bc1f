// Keep only the latest frame. A closed sidebar never decodes or draws previews.
export function trackPreview(api, changed) {
  let state = {phase: "idle", frame: null};
  let timer;
  function publish(patch, urgent = false) {
    state = {...state, ...patch};
    if (urgent) {
      clearTimeout(timer);
      timer = null;
      changed(state);
    } else if (!timer) {
      timer = setTimeout(() => { timer = null; changed(state); }, 16);
    }
  }
  const on = (type, fn) => api.addEventListener(type, event => fn(event.detail));
  const matches = id => state.phase === "running" && (!id || !state.id || id === state.id);
  on("execution_start", d => publish({phase: "running", id: d.prompt_id, frame: null, step: 0, total: 0}, true));
  on("progress", d => {
    if (matches(d.prompt_id) && d.max > 0)
      publish({step: d.value, total: d.max});
  });
  // Current ComfyUI emits both events for the same Blob. Ignore the duplicate,
  // including legacy copies of a frame belonging to another prompt.
  const tagged = new WeakSet();
  on("b_preview_with_metadata", d => {
    if (!(d.blob instanceof Blob)) return;
    tagged.add(d.blob);
    if (matches(d.jobId)) publish({frame: d.blob});
  });
  on("b_preview", blob => {
    if (matches() && blob instanceof Blob && !tagged.has(blob)) publish({frame: blob});
  });
  for (const [event, phase] of [["execution_success", "done"], ["execution_error", "error"],
    ["execution_interrupted", "stopped"]]) {
    on(event, d => { if (matches(d.prompt_id)) publish({phase}, true); });
  }
  on("reconnecting", () => {
    if (matches()) publish({phase: "disconnected", frame: null}, true);
  });
  return () => state;
}
