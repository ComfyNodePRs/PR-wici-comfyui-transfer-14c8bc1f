import {app} from "../../scripts/app.js";
import {upload} from "./upload.js";

function showImage(node, value) {
  const parts = /^(.+) \[([0-9a-f]{64})\]$/.exec(value);
  node.imgs = [];
  if (!parts) return;
  const image = new Image();
  image.onload = () => {
    if (node.widgets.find(w => w.name === "image")?.value !== value) return;
    node.imgs = [image];
    node.setDirtyCanvas(true, true);
  };
  image.src = "/api/view?" + new URLSearchParams({
    type: "input", filename: parts[1], subfolder: "wici/" + parts[2], preview: "webp;80",
  });
}

app.registerExtension({
  name: "WiCi.Transfer.LoadImage",
  beforeRegisterNodeDef(type, definition) {
    if (definition.name !== "WiCiLoadImage") return;
    const created = type.prototype.onNodeCreated;
    type.prototype.onNodeCreated = function (...args) {
      const result = created?.apply(this, args);
      const image = this.widgets.find(w => w.name === "image");
      const previous = image.callback;
      image.callback = (...values) => {
        previous?.apply(image, values);
        showImage(this, image.value);
      };
      const restore = this.onConfigure;
      this.onConfigure = (...values) => {
        const ret = restore?.apply(this, values);
        showImage(this, image.value);
        return ret;
      };
      let busy = false;
      const update = label => {
        button.label = label;
        this.setDirtyCanvas(true, true);
      };
      const choose = async file => {
        if (!file || busy) return;
        busy = true;
        button.disabled = true;
        image.disabled = true;
        // Do not accidentally run with the previous file while a replacement
        // is in flight or after a failed upload.
        image.value = "";
        showImage(this, "");
        try {
          const state = await upload(file, update);
          if (!image.options.values.includes(state.image)) image.options.values.push(state.image);
          image.value = state.image;
          image.callback(state.image);
          this.graph?.change();
          update(state.reused ? "Reused · Choose image" : "Uploaded · Choose image");
        } catch (error) {
          update("Retry · " + error.message);
        } finally {
          busy = false;
          button.disabled = false;
          image.disabled = false;
        }
      };
      const button = this.addWidget("button", "Choose image", null, () => {
        if (busy) return;
        const input = document.createElement("input");
        input.type = "file";
        input.accept = ".png,.jpg,.jpeg,.webp,.bmp";
        input.onchange = () => choose(input.files[0]);
        input.click();
      }, {serialize: false});
      this.onDragOver = event => Array.from(event.dataTransfer?.items || []).some(item => item.type.startsWith("image/"));
      this.onDragDrop = event => {
        const file = event.dataTransfer?.files[0];
        if (!file) return false;
        void choose(file);
        return true;
      };
      this.pasteFile = file => { void choose(file); return true; };
      this.setSize([Math.max(320, this.size[0]), Math.max(330, this.size[1])]);
      return result;
    };
  },
});
