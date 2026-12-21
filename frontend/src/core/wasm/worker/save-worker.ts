/* Copyright 2026 Marimo. All rights reserved. */

import type { PyodideInterface } from "pyodide";
import {
  createRPC,
  createRPCRequestHandler,
  createWorkerParentTransport,
  type RPCSchema,
} from "rpc-anywhere";
import { Deferred } from "../../../utils/Deferred";
import { prettyError } from "../../../utils/errors";
import { Logger } from "../../../utils/Logger";
import type { WasmSnapshot } from "../host";
import type { ParentSchema } from "../rpc";
import type { WasmRuntimeConfig } from "../runtime-config";
import { TRANSPORT_ID } from "./constants";
import { WasmFileSystem } from "./fs";
import { getController } from "./getController";
import { getPyodideVersion } from "./getPyodideVersion";

/**
 * Web worker responsible for saving the notebook.
 */

declare const self: Window & {
  pyodide: PyodideInterface;
};

const runtimeConfig = new Deferred<WasmRuntimeConfig>();

// Initialize
async function loadPyodideAndPackages() {
  try {
    const config = await runtimeConfig.promise;
    const pyodideVersion = getPyodideVersion(config.version);

    const controller = await getController(config.version);
    self.controller = controller;
    self.pyodide = await controller.bootstrap({
      ...config,
      pyodideVersion: pyodideVersion,
    });

    await controller.mountFilesystem?.({
      code: "",
      filename: null,
    });

    rpc.send.initialized({});
  } catch (error) {
    Logger.error("Error bootstrapping", error);
    rpc.send.initializedError({ error: prettyError(error) });
  }
}

const pyodideReadyPromise = loadPyodideAndPackages();

// Handle RPC requests
const requestHandler = createRPCRequestHandler({
  readNotebook: async () => {
    await pyodideReadyPromise;
    return WasmFileSystem.readNotebook(self.pyodide);
  },
  writeNotebook: async ({ filename, contents }: WasmSnapshot) => {
    await pyodideReadyPromise;
    const directory = filename.substring(0, filename.lastIndexOf("/"));
    if (directory) {
      self.pyodide.FS.mkdirTree(directory);
    }
    WasmFileSystem.writeBrowserNotebook(self.pyodide, filename, contents);
    await WasmFileSystem.persistFilesToRemote(self.pyodide);
  },
});

export type SaveWorkerSchema = RPCSchema<
  {
    messages: {
      // Emitted when the worker is ready
      ready: {};
      // Emitted when the Pyodide is initialized
      initialized: {};
      // Emitted when the Pyodide fails to initialize
      initializedError: { error: string };
    };
  },
  typeof requestHandler
>;

const rpc = createRPC<SaveWorkerSchema, ParentSchema>({
  transport: createWorkerParentTransport({
    transportId: TRANSPORT_ID,
  }),
  requestHandler,
});

rpc.addMessageListener("bootstrap", (config) => runtimeConfig.resolve(config));

rpc.send("ready", {});
