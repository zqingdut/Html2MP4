(() => {
  if (window.__HTML2MP4_CLOCK_INSTALLED__) return;
  window.__HTML2MP4_CLOCK_INSTALLED__ = true;

  let virtualNow = 0;
  const epochBase = 1765400000000; // Fixed deterministic epoch for Date.now()
  let nextRafId = 1;
  let rafQueue = new Map();
  let nextTimerId = 1;
  const timers = new Map();

  // Freeze performance.now() and Date.now()
  const origPerf = window.performance;
  try {
    Object.defineProperty(origPerf, 'now', {
      configurable: true,
      value: () => virtualNow,
    });
  } catch (_) {
    origPerf.now = () => virtualNow;
  }

  const OrigDate = Date;
  class VirtualDate extends OrigDate {
    constructor(...args) {
      if (args.length === 0) super(epochBase + virtualNow);
      else super(...args);
    }
    static now() {
      return epochBase + virtualNow;
    }
  }
  window.Date = VirtualDate;

  // Intercept requestAnimationFrame
  window.requestAnimationFrame = (cb) => {
    const id = nextRafId++;
    rafQueue.set(id, cb);
    return id;
  };
  window.cancelAnimationFrame = (id) => {
    rafQueue.delete(id);
  };

  // Intercept setTimeout / setInterval so timer-driven animations stay frame-locked
  window.setTimeout = (fn, delay = 0, ...args) => {
    const id = nextTimerId++;
    timers.set(id, {
      fn: typeof fn === 'function' ? () => fn(...args) : () => eval(fn),
      triggerAt: virtualNow + Math.max(0, Number(delay) || 0),
      interval: null,
    });
    return id;
  };
  window.clearTimeout = (id) => timers.delete(id);

  window.setInterval = (fn, delay = 16, ...args) => {
    const id = nextTimerId++;
    const step = Math.max(1, Number(delay) || 16);
    timers.set(id, {
      fn: typeof fn === 'function' ? () => fn(...args) : () => eval(fn),
      triggerAt: virtualNow + step,
      interval: step,
    });
    return id;
  };
  window.clearInterval = (id) => timers.delete(id);

  // Deterministic frame stepping entrypoint called by Html2MP4 CDP driver
  window.__HTML2MP4_STEP__ = (timeMs) => {
    virtualNow = timeMs;

    // 1. If the page implements explicit HyperFrames-compatible seek hook, call it first
    if (typeof window.__HTML2MP4_SEEK__ === 'function') {
      try {
        window.__HTML2MP4_SEEK__(timeMs / 1000.0);
      } catch (err) {
        console.error('[Html2MP4] __HTML2MP4_SEEK__ error:', err);
      }
    }

    // 2. Fire due timers
    for (const [id, t] of Array.from(timers.entries())) {
      if (t.triggerAt <= virtualNow) {
        if (t.interval !== null) {
          t.triggerAt += t.interval;
        } else {
          timers.delete(id);
        }
        try {
          t.fn();
        } catch (err) {
          console.error('[Html2MP4] timer error:', err);
        }
      }
    }

    // 3. Flush one generation of requestAnimationFrame callbacks
    const currentBatch = rafQueue;
    rafQueue = new Map();
    for (const cb of currentBatch.values()) {
      try {
        cb(virtualNow);
      } catch (err) {
        console.error('[Html2MP4] rAF error:', err);
      }
    }

    return virtualNow;
  };
})();
