// MediaPipe tasks-vision (1.x) creates a usage-telemetry logger that POSTs to Google every
// minute, with no opt-out. Candidates' exam sessions should only talk to this server, so we
// answer those requests locally (the CSP blocks them too, as a second layer).
//
// Its WASM runtime also prints benign start-up lines through console.error and console.warn;
// drop just those lines so real problems stand out.
const TELEMETRY_PREFIX = "https://odml.pa.googleapis.com/";
const BENIGN_STDERR = /^INFO: Created TensorFlow Lite XNNPACK delegate/;
const BENIGN_WARN = /gl_context\.cc:\d+\] OpenGL error checking is disabled/;

if (!globalThis.__intelliproctorQuiet) {
  globalThis.__intelliproctorQuiet = true;

  const realFetch = globalThis.fetch.bind(globalThis);
  globalThis.fetch = (input, init) => {
    const url = typeof input === "string" ? input : input?.url ?? String(input);
    if (url.startsWith(TELEMETRY_PREFIX)) return Promise.resolve(new Response(null, { status: 204 }));
    return realFetch(input, init);
  };

  const realWarn = console.warn.bind(console);
  console.warn = (...args) => {
    if (typeof args[0] === "string" && BENIGN_WARN.test(args[0])) return;
    realWarn(...args);
  };

  const realError = console.error.bind(console);
  console.error = (...args) => {
    if (typeof args[0] === "string" && BENIGN_STDERR.test(args[0])) return;
    realError(...args);
  };
}
