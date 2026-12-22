/* Copyright 2026 Marimo. All rights reserved. */
import { loadPyodide, type PyodideInterface } from "pyodide";
import type { PyCallable, PyProxy } from "pyodide/ffi";
import { invariant } from "../../../utils/invariant";
import { once } from "../../../utils/once";
import { Logger } from "../../../utils/Logger";
import { WasmFileSystem } from "./fs";
import { getMarimoWheel } from "./getMarimoWheel";
import { t } from "./tracer";
import type { SerializedBridge, WasmController, WasmSession } from "./types";
import { shouldLoadDuckDBPackages } from "../utils";

const MAKE_SNAPSHOT = false;
type SessionResources = [
  bridge: PyProxy,
  init: PyCallable,
  packages: PyProxy,
  stop: PyCallable,
];

// This class initializes the wasm environment
// We would like this initialization to be parallelizable
// however, there is some waterfall in the initialization process
// 1. Load Pyodide
// 2. Install marimo and its required dependencies
// 3. Install the dependencies from the notebook
//   3.a Install from pyodide supported wheels
//   3.b Install from micropip
// 4. Initialize the notebook

/**
 * The distribution name of a PEP 508 requirement: "pandas>=2" -> "pandas".
 *
 * Extras, markers and URL forms are all cut at their first delimiter, which is
 * enough for the "already installed" lookups this is used for.
 */
export function requirementName(requirement: string): string {
  // Trim first: a leading space would otherwise split into an empty name.
  return requirement.trim().split(/[[<>=!~;@\s]/)[0];
}

export class DefaultWasmController implements WasmController {
  protected pyodide: PyodideInterface | null = null;
  private packageLoadQueue = Promise.resolve();
  private sessionGeneration = 0;
  private sessions = new Set<WasmSession>();

  public get requirePyodide() {
    invariant(this.pyodide, "Pyodide not loaded");
    return this.pyodide;
  }

  public async bootstrap(
    opts: Parameters<WasmController["bootstrap"]>[0],
  ): Promise<PyodideInterface> {
    const pyodide = await this.loadPyodideAndPackages(opts);

    if (MAKE_SNAPSHOT) {
      const snapshot = pyodide.makeMemorySnapshot();
      Logger.log("Snapshot size (mb):", snapshot.byteLength / 1024 / 1024);
    }

    return pyodide;
  }

  private async loadPyodideAndPackages(
    opts: Parameters<WasmController["bootstrap"]>[0],
  ): Promise<PyodideInterface> {
    if (!loadPyodide) {
      throw new Error("loadPyodide is not defined");
    }
    // Load pyodide and packages
    const span = t.startSpan("loadPyodide");
    try {
      // Without this, this fails in Firefox with
      // `Could not extract indexURL path from pyodide module`
      // This fixes for Firefox and does not break Chrome/others
      const indexURL =
        opts.pyodideIndexUrl ??
        `https://cdn.jsdelivr.net/pyodide/${opts.pyodideVersion}/full/`;
      const pyodide = await loadPyodide({
        // Perf: These get loaded while pyodide is being bootstrapped
        packages: [
          "micropip",
          "msgspec",
          getMarimoWheel(),
          "Markdown",
          "pymdown-extensions",
          "narwhals",
          "packaging",
        ],
        _makeSnapshot: MAKE_SNAPSHOT,
        lockFileURL:
          opts.pyodideLockfileUrl ??
          `https://wasm.marimo.app/pyodide-lock.json?v=${opts.version}&pyodide=${opts.pyodideVersion}`,
        indexURL,
        // Since Pyodide 0.28.0, when lockFileURL is set, the package base URL
        // defaults to the lockfile's URL (wasm.marimo.app) instead of indexURL.
        // Unlike Node, browsers get no CDN fallback on a failed fetch, so we
        // should pin packageBaseUrl to indexURL to restore
        // the resolution akin to pre-0.28.
        packageBaseUrl: indexURL,
        convertNullToNone: true,
      });
      if (opts.pypiIndexUrl) {
        const micropip = pyodide.pyimport("micropip");
        try {
          micropip.set_index_urls(opts.pypiIndexUrl);
        } finally {
          micropip.destroy();
        }
      }
      this.pyodide = pyodide;
      span.end("ok");
      return pyodide;
    } catch (error) {
      Logger.error("Failed to load Pyodide", error);
      throw error;
    }
  }

  public async mountFilesystem(opts: {
    code: string;
    filename: string | null;
  }) {
    const span = t.startSpan("mountFilesystem");
    // Set up the filesystem
    WasmFileSystem.createHomeDir(this.requirePyodide);
    WasmFileSystem.mountFS(this.requirePyodide);
    await WasmFileSystem.populateFilesToMemory(this.requirePyodide);
    span.end("ok");
    return WasmFileSystem.initNotebookCode({
      pyodide: this.requirePyodide,
      code: opts.code,
      filename: opts.filename,
    });
  }

  public async prepareSession(
    opts: Parameters<WasmController["prepareSession"]>[0],
  ): Promise<WasmSession> {
    const sessionGeneration = this.sessionGeneration;
    const { code, filename, queryParameters, userConfig } = opts;
    self.query_params = queryParameters;
    self.user_config = userConfig;
    const configOverrides = opts.configOverrides ?? {};
    self.config_overrides = configOverrides;

    const span = t.startSpan("prepareSession.runPython");
    const nbFilename = filename || WasmFileSystem.NOTEBOOK_FILENAME;
    const sessionResources = this.requirePyodide.runPython(
      `
      print("[py] Starting marimo...")
      import asyncio
      import gc
      import js
      from marimo._pyodide.bootstrap import create_session

      assert js.query_params, "query_params is not defined"

      def create_session_resources():
        session, bridge = create_session(
          filename="${nbFilename}",
          query_params=js.query_params.to_py(),
          user_config=js.user_config.to_py(),
          config_overrides=js.config_overrides.to_py(),
        )
        session_task = None

        def init(auto_instantiate):
          nonlocal session_task
          initialized = session.instantiate(auto_run=auto_instantiate)
          session_task = asyncio.create_task(session.start())
          return initialized

        async def stop():
          nonlocal bridge, session, session_task
          task = session_task
          kernel_task = getattr(session, "kernel_task", None)
          if kernel_task is None:
            if task is not None:
              task.cancel()
          else:
            kernel_task.stop()
          if task is not None:
            await asyncio.gather(task, return_exceptions=True)
          if bridge is not None:
            bridge.close()
            bridge.session = None
          task = None
          kernel_task = None
          session_task = None
          session = None
          bridge = None
          gc.collect()

        with open("${nbFilename}", "r") as f:
          packages = session.find_packages(f.read())

        return bridge, init, packages, stop

      create_session_resources()`,
    ) as PyProxy;
    span.end();
    let bridgeProxy!: PyProxy;
    let initSession!: PyCallable;
    let packagesProxy!: PyProxy;
    let stopSession!: PyCallable;
    try {
      [bridgeProxy, initSession, packagesProxy, stopSession] =
        sessionResources as unknown as SessionResources;
    } finally {
      sessionResources.destroy();
    }
    let foundPackages: Set<string>;
    try {
      foundPackages = new Set<string>(packagesProxy.toJs());
    } catch (error) {
      bridgeProxy.destroy();
      initSession.destroy();
      stopSession.destroy();
      throw error;
    } finally {
      packagesProxy.destroy();
    }
    let stopped = false;
    let stopping: Promise<void> | undefined;
    const releaseInit = once(() => initSession.destroy());
    const isStopped = () =>
      stopped || sessionGeneration !== this.sessionGeneration;
    // Load in parallel with subscription setup; only start() executes cells.
    const dependenciesReady = this.packageLoadQueue.then(() => {
      if (isStopped()) {
        return;
      }
      return this.loadNotebookDeps(code, foundPackages);
    });
    this.packageLoadQueue = dependenciesReady.catch(() => undefined);
    const session: WasmSession = {
      bridge: bridgeProxy as unknown as SerializedBridge,
      start: once(async () => {
        try {
          if (isStopped()) {
            return;
          }
          await dependenciesReady;
          if (!isStopped()) {
            await initSession(userConfig.runtime.auto_instantiate);
          }
        } catch (error) {
          if (!isStopped()) {
            throw error;
          }
        } finally {
          releaseInit();
        }
      }),
      stop: () => {
        stopped = true;
        releaseInit();
        stopping ??= (async () => {
          await stopSession();
          stopSession.destroy();
          bridgeProxy.destroy();
          this.sessions.delete(session);
        })().catch((error: unknown) => {
          stopping = undefined;
          throw error;
        });
        return stopping;
      },
    };
    this.sessions.add(session);
    return session;
  }

  public async stopSession(): Promise<void> {
    this.sessionGeneration += 1;
    const sessions = [...this.sessions];
    let hasFailure = false;
    let firstFailure: unknown;
    for (const session of sessions) {
      try {
        await session.stop();
      } catch (error) {
        if (!hasFailure) {
          hasFailure = true;
          firstFailure = error;
        }
      }
    }
    if (hasFailure) {
      throw firstFailure;
    }
  }

  private async loadNotebookDeps(code: string, foundPackages: Set<string>) {
    const pyodide = this.requirePyodide;

    if (shouldLoadDuckDBPackages(code, foundPackages)) {
      // We need pandas and duckdb for mo.sql and for remote duckdb sources
      code = `import pandas\n${code}`;
      code = `import duckdb\n${code}`;
      code = `import sqlglot\n${code}`;

      // Polars + SQL requires pyarrow, and installing
      // after notebook load does not work. As a heuristic,
      // if it appears that the notebook uses polars, add pyarrow.
      if (code.includes("polars")) {
        code = `import pyarrow\n${code}`;
      }
    }

    // Add:
    // 1. additional dependencies of marimo that are lazily loaded.
    // 2. pyodide-http, a patch to make basic http requests work in pyodide
    //
    // These packages are included with Pyodide, which is why we don't add them
    // to `foundPackages`:
    // https://pyodide.org/en/stable/usage/packages-in-pyodide.html
    code = `import docutils\n${code}`;
    code = `import pygments\n${code}`;
    code = `import jedi\n${code}`;
    code = `import pyodide_http\n${code}`;

    const imports = [...foundPackages];

    // Load from pyodide
    let loadSpan = t.startSpan("pyodide.loadPackage");
    await pyodide.loadPackagesFromImports(code, {
      errorCallback: Logger.error,
      messageCallback: Logger.log,
    });
    loadSpan.end();

    // Load from micropip.
    //
    // `imports` are PEP 508 requirements and may carry a version specifier
    // ("pandas>=2", "nltools==0.6.0.dev2"). micropip wants them whole, but the
    // "do we already have this?" checks below are keyed by name, so compare on
    // the name and install the requirement.
    loadSpan = t.startSpan("micropip.install");
    const missingPackages = imports.filter(
      (pkg) => !pyodide.loadedPackages[requirementName(pkg)],
    );
    if (missingPackages.length > 0) {
      const byName = missingPackages.map(
        (pkg) => [requirementName(pkg), pkg] as const,
      );
      await pyodide
        .runPythonAsync(`
        import micropip
        import sys
        # Filter out builtins
        missing = [req for name, req in ${JSON.stringify(byName)} if name not in sys.modules]
        if len(missing) > 0:
          print("Loading from micropip:", missing)
          await micropip.install(missing)
      `)
        .catch((error) => {
          // Don't let micropip loading failures stop the notebook from loading
          Logger.error("Failed to load packages from micropip", error);
        });
    }
    loadSpan.end();
  }
}
