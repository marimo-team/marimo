// Copyright 2026 Marimo. All rights reserved.
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { runInNewContext } = require("node:vm");
const { test } = require("node:test");
const { worker, page } = JSON.parse(readFileSync(0, "utf8"));
const APP_SCOPE = "https://example.com/app/";
const PUBLIC_FILE = `${APP_SCOPE}public/file`;

function windowClient(postMessage, frameType = "top-level") {
  return { type: "window", frameType, postMessage };
}

function replyingClient(reply, frameType) {
  return windowClient((_, ports) => ports[0].postMessage(reply), frameType);
}

function assertReleased(sw) {
  assert.equal(sw.timers.size, 0);
  for (const channel of sw.channels) {
    assert.equal(channel.closedPorts.size, 2);
  }
}

// Use the injected script so tests cover both sides of the protocol.
const pageListeners = {};
const registration = { active: { postMessage() {} } };
runInNewContext(page, {
  navigator: {
    serviceWorker: {
      addEventListener: (type, listener) => {
        pageListeners[type] = listener;
      },
      register: async () => registration,
    },
  },
  console,
});

function startWorker({
  scope = APP_SCOPE,
  fetchResponse = async (request) => request,
} = {}) {
  const listeners = {};
  const timers = new Map();
  const requests = [];
  const channels = [];
  // Insertion order stands in for focus order.
  const clients = new Map([
    [
      "first",
      windowClient((data, ports) => pageListeners.message({ data, ports })),
    ],
    ["second", replyingClient({ notebookId: "other.py" })],
    ["silent", windowClient(() => {})],
    [
      "closed",
      windowClient(() => {
        throw new Error("Client closed");
      }),
    ],
  ]);
  runInNewContext(worker, {
    self: {
      registration: { scope },
      clients: {
        get: async (id) => clients.get(id),
        matchAll: async ({ type }) =>
          [...clients.values()].filter((client) => client.type === type),
      },
      addEventListener: (type, listener) => {
        listeners[type] = listener;
      },
    },
    URL,
    Headers,
    Request,
    MessageChannel: class extends MessageChannel {
      constructor() {
        super();
        this.closedPorts = new Set();
        for (const port of [this.port1, this.port2]) {
          const close = port.close.bind(port);
          port.close = () => {
            this.closedPorts.add(port);
            close();
          };
        }
        channels.push(this);
      }
    },
    setTimeout: (fn, delay) => {
      assert.equal(delay, 5000);
      timers.set(fn, fn);
      return fn;
    },
    clearTimeout: (id) => timers.delete(id),
    fetch: async (request) => {
      requests.push(request);
      return fetchResponse(request);
    },
  });
  function dispatch(url, clientId = "first", options = {}) {
    const request = new Request(url, options);
    let response;
    listeners.fetch({
      request,
      clientId,
      respondWith: (value) => {
        response = value;
      },
    });
    return { request, response };
  }
  return { dispatch, timers, requests, clients, channels };
}

test("fresh workers resolve concurrent requests from the correct notebook", async () => {
  for (const scope of ["https://example.com/", APP_SCOPE]) {
    // Fresh worker instances have received no page-load message.
    const sw = startWorker({ scope });
    const url = `${scope}public/logo.png`;
    const results = await Promise.all([
      sw.dispatch(url, "first", {
        mode: "no-cors",
        credentials: "include",
        cache: "reload",
      }).response,
      sw.dispatch(url, "second", { headers: { Range: "bytes=0-10" } }).response,
    ]);
    assert.equal(results[0].headers.get("X-Notebook-Id"), "path%2Fnotebook.py");
    assert.equal(results[0].url, url);
    assert.equal(results[0].mode, "same-origin");
    assert.equal(results[0].credentials, "include");
    assert.equal(results[0].cache, "reload");
    assert.equal(results[1].headers.get("X-Notebook-Id"), "other.py");
    assert.equal(results[1].headers.get("Range"), "bytes=0-10");
    assertReleased(sw);
  }
});

test("frames, workers, and navigations use the most recently focused tab", async () => {
  const sw = startWorker();
  let askedNonWindow = false;
  const ask = () => {
    askedNonWindow = true;
  };
  sw.clients.set("frame", windowClient(ask, "nested"));
  sw.clients.set("worker", {
    type: "worker",
    frameType: "none",
    postMessage: ask,
  });
  for (const clientId of ["frame", "worker", "", "missing"]) {
    const forwarded = await sw.dispatch(PUBLIC_FILE, clientId).response;
    assert.equal(forwarded.headers.get("X-Notebook-Id"), "path%2Fnotebook.py");
  }
  assert.equal(askedNonWindow, false);
  assertReleased(sw);
});

test("the fallback skips tabs that cannot answer", async () => {
  const sw = startWorker();
  const second = sw.clients.get("second");
  sw.clients.delete("first");
  sw.clients.delete("second");
  async function navigate() {
    const { request, response } = sw.dispatch(PUBLIC_FILE, "");
    await new Promise(setImmediate);
    for (const expire of sw.timers.values()) expire();
    return { request, forwarded: await response };
  }

  const unanswered = await navigate();
  assert.equal(unanswered.forwarded, unanswered.request);

  // Silent and closed tabs are now focused more recently than this one.
  sw.clients.set("second", second);
  const { forwarded } = await navigate();
  assert.equal(forwarded.headers.get("X-Notebook-Id"), "other.py");
  assertReleased(sw);
});

test("only intercepts the app public route on the same origin", () => {
  const sw = startWorker();
  for (const url of [
    "https://cdn.example.com/app/public/logo.png",
    "https://example.com/public/logo.png",
    "https://example.com/app/other/public/logo.png",
    "https://example.com/app/asset?path=/public/logo.png",
    "https://example.com/app/publicity/logo.png",
    "http://example.com/app/public/logo.png",
    "https://example.com:8443/app/public/logo.png",
    "https://example.com/app/public/../private/logo.png",
    "https://example.com/app/public",
  ]) {
    assert.equal(sw.dispatch(url).response, undefined);
  }
  assert.equal(sw.requests.length, 0);
});

test("closed tabs and malformed replies fall back without a header", async () => {
  const sw = startWorker();
  for (const reply of [
    null,
    undefined,
    {},
    { notebookId: "" },
    { notebookId: [] },
    { notebookId: 123 },
  ]) {
    sw.clients.set("malformed", replyingClient(reply));
    const { request, response } = sw.dispatch(PUBLIC_FILE, "malformed");
    assert.equal(await response, request);
  }
  const { request, response } = sw.dispatch(PUBLIC_FILE, "closed");
  assert.equal(await response, request);
  assertReleased(sw);
});

test("a silent tab times out independently and late replies cannot refetch", async () => {
  const sw = startWorker();
  let replyPort;
  sw.clients.set(
    "delayed",
    windowClient((_, ports) => {
      replyPort = ports[0];
    }),
  );
  const { request, response } = sw.dispatch(PUBLIC_FILE, "delayed");
  const other = await sw.dispatch(PUBLIC_FILE, "second").response;
  assert.equal(other.headers.get("X-Notebook-Id"), "other.py");
  await new Promise(setImmediate);
  assert.equal(sw.timers.size, 1);
  for (const expire of sw.timers.values()) expire();
  assert.equal(await response, request);
  replyPort.postMessage({ notebookId: "late.py" });
  await new Promise(setImmediate);
  assert.equal(sw.requests.length, 2);
  assertReleased(sw);
});

test("message deserialization errors fall back and release ports and timers", async () => {
  const sw = startWorker();
  const { request, response } = sw.dispatch(PUBLIC_FILE, "silent");
  await new Promise(setImmediate);
  sw.channels[0].port1.dispatchEvent(new MessageEvent("messageerror"));
  assert.equal(await response, request);
  assertReleased(sw);
});

test("preserves method, body, headers, redirect policy, and cancellation", async () => {
  const sw = startWorker();
  const abort = new AbortController();
  const { request, response } = sw.dispatch(PUBLIC_FILE, "first", {
    method: "POST",
    body: "payload",
    redirect: "error",
    signal: abort.signal,
    headers: { "Content-Type": "text/plain", "X-Notebook-Id": "stale.py" },
  });
  const forwarded = await response;
  assert.equal(forwarded.method, "POST");
  assert.equal(await forwarded.text(), "payload");
  assert.equal(forwarded.redirect, "error");
  assert.equal(forwarded.headers.get("Content-Type"), "text/plain");
  assert.equal(forwarded.headers.get("X-Notebook-Id"), "path%2Fnotebook.py");
  assert.equal(request.headers.get("X-Notebook-Id"), "stale.py");
  abort.abort();
  assert.equal(forwarded.signal.aborted, true);
});

test("network errors reject promptly and HTTP errors pass through", async () => {
  for (const client of ["first", "closed"]) {
    const error = new TypeError("Network unavailable");
    const failed = startWorker({
      fetchResponse: async () => {
        throw error;
      },
    });
    await assert.rejects(
      failed.dispatch(PUBLIC_FILE, client).response,
      (actual) => actual === error,
    );
    assert.equal(failed.requests.length, 1);
    assertReleased(failed);
    for (const status of [403, 404, 500]) {
      const httpError = new Response("unavailable", { status });
      const sw = startWorker({ fetchResponse: async () => httpError });
      assert.equal(await sw.dispatch(PUBLIC_FILE, client).response, httpError);
      assert.equal(sw.requests.length, 1);
    }
  }
});

test("page ignores unrelated messages and requests without a reply port", () => {
  let replies = 0;
  const port = {
    postMessage() {
      replies++;
    },
  };
  for (const data of [null, undefined, {}, { type: "another-message" }]) {
    pageListeners.message({ data, ports: [port] });
  }
  pageListeners.message({
    data: { type: "marimo:get-notebook-id" },
    ports: [],
  });
  assert.equal(replies, 0);
});

test("registration supports first installs and older active workers", async () => {
  for (const hasActiveWorker of [false, true]) {
    const messages = [];
    const errors = [];
    runInNewContext(page, {
      navigator: {
        serviceWorker: {
          addEventListener() {},
          register: async (url) => {
            assert.equal(url, "./public-files-sw.js?v=3");
            return {
              active: hasActiveWorker
                ? {
                    postMessage: (message) => messages.push(message.notebookId),
                  }
                : null,
            };
          },
        },
      },
      console: { error: (...args) => errors.push(args) },
    });
    await new Promise(setImmediate);
    assert.deepEqual(errors, []);
    assert.deepEqual(messages, hasActiveWorker ? ["path%2Fnotebook.py"] : []);
  }
});
