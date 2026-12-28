// Runs the PIC away from the page, so the board never freezes.

import { CLOCK, extraTimeFor, Pic, THINKING_TIME } from "./pic.js";

const FRAME = 16; // ms
const CHUNK = 1_000_000; // cycles
const AHEAD = 4; // times what a move takes, in the turn of the player
const SMOOTHING = 0.1; // weight of each frame in 'speed'

let pic;
let epoch = 0;
let realTime = false;
let running = false;
let lastFrameStart = 0;
let speed = 0; // of the emulator, compared to the chip

async function load(file) {
  const response = await fetch(new URL(file, import.meta.url));
  if (!response.ok) throw new Error(`${file}: HTTP ${response.status}`);
  return response;
}

const ready = Promise.all([
  load("pic.wasm").then((response) => response.arrayBuffer()),
  load("main.hex").then((response) => response.text()),
]).then(async ([wasm, hex]) => {
  pic = await Pic.load(wasm, hex);
});

// Browsers make a setTimeout() of 0 wait for 4 ms, and the PIC would lose a
// fifth of the time.
const nextFrame = new MessageChannel();
nextFrame.port1.onmessage = frame;

function run(cycles) {
  for (const line of pic.run(cycles))
    postMessage({ type: "line", epoch, time: performance.now(), ...line });
}

function frame() {
  const start = performance.now();
  if (realTime) {
    // After a pause of the browser, do not try to catch up.
    run(Math.round((Math.min(start - lastFrameStart, 100) * CLOCK) / 1000));
  } else {
    const cycles = pic.cycles;
    while (!pic.idle && performance.now() - start < FRAME) run(CHUNK);
    const time = performance.now() - start;
    // A frame cut short says little about the speed.
    if (time >= FRAME) {
      const now = ((pic.cycles - cycles) * 1000) / CLOCK / time;
      speed += (now - speed) * (speed ? SMOOTHING : 1);
      const times = extraTimeFor(speed);
      pic.extraTime = times;
      pic.aheadLimit = AHEAD * times * THINKING_TIME * CLOCK;
    }
  }
  lastFrameStart = start;

  const pixels = pic.displayChanged ? pic.display() : null;
  postMessage(
    {
      type: "frame",
      epoch,
      cycles: pic.cycles,
      thinkingAhead: pic.thinkingAhead,
      pixels,
    },
    pixels ? [pixels.buffer] : [],
  );
  running = !pic.idle;
  if (!running) return;
  if (realTime) setTimeout(frame, FRAME);
  else nextFrame.port2.postMessage(null);
}

const actions = {
  reset: () => pic.reset(),
  restore: ({ key }) => pic.restore(key),
  save: ({ key }) => pic.save(key),
  send: ({ text }) => pic.send(text),
  speed: (message) => {
    realTime = message.realTime;
    pic.aheadLimit = realTime ? Infinity : 0;
    if (realTime) pic.extraTime = 1;
  },
};

onmessage = async ({ data }) => {
  try {
    await ready;
  } catch (error) {
    postMessage({ type: "error", text: error.message });
    return;
  }
  epoch = data.epoch ?? epoch;
  actions[data.type](data);
  if (!running) {
    running = true;
    lastFrameStart = performance.now();
    setTimeout(frame);
  }
};
