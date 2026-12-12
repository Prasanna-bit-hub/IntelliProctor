// MediaPipe tasks-vision (1.x) creates a usage-telemetry logger that POSTs to Google every
// minute, with no opt-out. Candidates' exam sessions should only talk to this server, so we
// answer those requests locally (the CSP blocks them too, as a second layer).
//
// Its WASM runtime also prints a benign INFO line through console.error; drop just that line.
const TELEMETRY_PREFIX = "https://odml.pa.googleapis.com/";
const BENIGN_STDERR = /^INFO: Created TensorFlow Lite XNNPACK delegate/;

if (!globalThis.__intelliproctorQuiet) {
  globalThis.__intelliproctorQuiet = true;

  const realFetch = globalThis.fetch.bind(globalThis);
  globalThis.fetch = (input, init) => {
    const url = typeof input === "string" ? input : input?.url ?? String(input);
    if (url.startsWith(TELEMETRY_PREFIX)) return Promise.resolve(new Response(null, { status: 204 }));
    return realFetch(input, init);
  };

  const realError = console.error.bind(console);
  console.error = (...args) => {
    if (typeof args[0] === "string" && BENIGN_STDERR.test(args[0])) return;
    realError(...args);
  };
}
