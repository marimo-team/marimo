/* Copyright 2026 Marimo. All rights reserved. */
import { DefaultWasmController } from "./bootstrap";
import { CUSTOM_CONTROLLER_SUFFIX } from "./constants";
import type { WasmController } from "./types";

export async function getController(version: string): Promise<WasmController> {
  // Standard builds omit /wasm/controller.js. Only opted-in hosts should fetch it.
  if (!self.name?.includes(CUSTOM_CONTROLLER_SUFFIX)) {
    return new DefaultWasmController();
  }
  try {
    const controller = await import(
      /* @vite-ignore */ `/wasm/controller.js?version=${version}`
    );
    if (controller.mountWorkspace && !controller.bootstrap) {
      return Object.assign(new DefaultWasmController(), {
        mountWorkspace: controller.mountWorkspace,
      });
    }
    return controller;
  } catch {
    return new DefaultWasmController();
  }
}
