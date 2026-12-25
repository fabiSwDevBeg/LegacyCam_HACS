import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const components = new Map();
const window = { location: { search: "" } };
const element = (tag) => ({
  tag, children: [],
  append(...children) { this.children.push(...children); },
  setAttribute() {},
  addEventListener() {},
});
const document = { createElement: element };
runInNewContext(readFileSync("custom_components/legacycam/frontend/panel.js", "utf8"), {
  customElements: { define: (name, type) => components.set(name, type) },
  HTMLElement: class { attachShadow() {} get isConnected() { return true; } },
  Option: class { constructor(label, value) { Object.assign(this, { label, value }); } },
  document, window, URLSearchParams, Intl,
});

const camera = "camera-entry";
const clip = "legacycam_20261225_102130_aabbccddeeff_●_1p1f.mp4";
const start = Date.UTC(2026, 11, 25, 10, 21, 30) / 1000;
const security = new (components.get("legacycam-security-panel"))();
security._hass = { language: "it" };
security.t = { faces: "Volti", play: "Riproduci" };
const card = security._reviewCard(camera, { kind: "faces", start, clip, image: "" });
const link = new URL(card.children.at(-1).children.at(-1).href, "http://homeassistant");
assert.equal(link.pathname, "/legacycam");
assert.equal(link.searchParams.get("camera"), camera);
assert.equal(link.searchParams.get("clip"), clip);
assert.equal(link.searchParams.get("start"), String(start));

window.location.search = link.search;
const panel = new (components.get("legacycam-panel"))();
panel.t = { loading: "Loading", error: "Error" };
const requests = [];
panel._hass = {
  async callApi(method, path) {
    requests.push(path);
    if (path === "legacycam/cameras") return { cameras: [{id: camera, name: "Salotto"}], archives: [] };
    return { url: "/api/legacycam/clip/signed" };
  },
};
panel.$ = {
  message: {}, camera: { replaceChildren() {}, add() {} }, search: {}, from: {}, to: {},
  player: { scrollIntoView() {} }, markPositive: {},
  video: { async play() {} },
};
panel._cameraList = () => {};
panel._closeVideo = () => {};
panel._search = async () => { panel._request++; };

await panel._load();
assert.equal(panel.$.camera.value, camera + "/camera");
assert.ok(panel.$.from.value);
assert.equal(panel.$.from.value, panel.$.to.value);
assert.deepEqual(requests, [
  "legacycam/cameras", "legacycam/recordings/" + camera + "/camera?clip=" + encodeURIComponent(clip),
]);
assert.equal(panel.$.video.src, "/api/legacycam/clip/signed");
assert.equal(panel.$.player.hidden, false);
console.log("Security opens the corresponding signed clip in Recordings.");
