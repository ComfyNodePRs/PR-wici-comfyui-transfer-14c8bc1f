import test from "node:test";
import assert from "node:assert/strict";
import {upload} from "../web/upload.js";

const key = "a".repeat(64);
test("retry sends original filename and resumes after a lost response", async () => {
  const file = new File([new Uint8Array(1024 * 1024 + 27)], "熊猫.PNG");
  const paths = [];
  let attempts = 0;
  const result = await upload(file, () => {}, async (path, method, data) => {
    if (method === "POST") {
      const meta = JSON.parse(data);
      assert.equal(meta.name, file.name);
      assert.equal(meta.hashes.length, 2);
      return {key, offset: attempts++ ? 1048576 : 0};
    }
    paths.push(path);
    if (paths.length === 1) throw Error("lost");
    assert.equal(data.size, 27);
    return {key, offset: file.size, image: file.name + " [" + key + "]"};
  }, async () => {});
  assert.deepEqual(paths, ["/" + key + "/0", "/" + key + "/1048576"]);
  assert.equal(result.offset, file.size);
});

test("duplicate skips PUT and names are preserved", async () => {
  for (const name of ["test.png", "TEST.png", "other.png"]) {
    const file = new File(["data"], name);
    const result = await upload(file, () => {}, async (_path, method, data) => {
      assert.equal(method, "POST");
      assert.equal(JSON.parse(data).name, name);
      return {key, image: name + " [" + key + "]", offset: file.size, reused: true};
    }, async () => {});
    assert(result.reused);
  }
});
