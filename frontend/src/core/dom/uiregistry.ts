/* Copyright 2026 Marimo. All rights reserved. */

import { generateUUID } from "@/utils/uuid";
import { dequal } from "dequal";
import { Logger } from "@/utils/Logger";
import type { CellId, UIElementId } from "../cells/ids";
import {
  MarimoIncomingMessageEvent,
  MarimoValueReadyEvent,
  MarimoValueUpdateEvent,
  type ValueType,
} from "./events";
import { parseInitialValue } from "./htmlUtils";

/**
 * Kernel-initiated UI value update, sent via the existing
 * `send-ui-element-message` channel when `set_ui_value` (code_mode)
 * changes a widget's value so the frontend can reflect the new state.
 */
interface UIValueUpdateMessage {
  type: "marimo-ui-value-update";
  value: ValueType;
}

function isUIValueUpdateMessage(msg: unknown): msg is UIValueUpdateMessage {
  if (typeof msg !== "object" || msg === null) {
    return false;
  }
  return "type" in msg && msg.type === "marimo-ui-value-update";
}

interface UIElementEntry {
  objectId: string;
  cloneEdit?: { token: string; modelId?: string; confirmed: ValueType };
  value: ValueType;
  // elements synchronized by a UIElement (in the DOM, each
  // <marimo-ui-element>'s first child)
  elements: Set<HTMLElement>;
}

function updateViews(
  entry: UIElementEntry,
  value: ValueType,
  {
    initiator,
    notifyParents = false,
  }: { initiator?: HTMLElement; notifyParents?: boolean } = {},
) {
  entry.value = value;
  for (const element of entry.elements) {
    if (element !== initiator) {
      element.dispatchEvent(
        MarimoValueUpdateEvent.create({
          bubbles: notifyParents,
          composed: true,
          detail: { value, element },
        }),
      );
    }
  }
}

/* UIElementRegistry
 *
 * Maintains state for each UI element that is rendered in the
 * DOM (including shadow DOMs), and handles dispatching of events
 * to UI elements when values are updated.
 *
 * Expects object IDs to have the form <cellId>-<suffixId>
 */
export class UIElementRegistry {
  // maps UIElement objectIds to entries.
  public entries: Map<UIElementId, UIElementEntry>;

  /**
   * Shared instance of UIElementRegistry since this must be a singleton.
   */
  public static get INSTANCE(): UIElementRegistry {
    const KEY = "_marimo_private_UIElementRegistry";
    if (!window[KEY]) {
      window[KEY] = new UIElementRegistry();
    }
    return window[KEY] as UIElementRegistry;
  }

  private constructor() {
    this.entries = new Map();
  }

  public has(objectId: UIElementId): boolean {
    return this.entries.has(objectId);
  }

  public set(objectId: UIElementId, value: ValueType): void {
    if (this.entries.has(objectId)) {
      Logger.debug(
        "UIElementRegistry overwriting entry for objectId.",
        objectId,
      );
    }
    this.entries.set(objectId, {
      objectId: objectId,
      value: value,
      elements: new Set(),
    });
  }

  /**
   * Register an instance of a UIElement
   *
   * @param objectId - id of the UIElement
   * @param instance - the HTMLElement that the UIElement wraps
   */
  public registerInstance(objectId: UIElementId, instance: HTMLElement) {
    const entry = this.entries.get(objectId);
    if (entry === undefined) {
      this.entries.set(objectId, {
        objectId: objectId,
        value: parseInitialValue(instance, this),
        elements: new Set([instance]),
      });
    } else {
      entry.elements.add(instance);
    }
  }

  /**
   * Remove an instance of a UIElement
   *
   * @remarks
   * Should be called when a UIElement node is removed from the DOM.
   *
   * @param objectId - id of the UIElement
   * @param instance - the HTMLElement to remove
   *
   */
  public removeInstance(objectId: UIElementId, instance: HTMLElement) {
    const entry = this.entries.get(objectId);
    // The UIElement can be removed from the registry before all
    // instances are removed: UIElement removal is triggered
    // when the tied Python object goes out of scope, but instance
    // removal is triggered when the instance is removed from the DOM
    // (which can happen after Python deconstruction)
    if (entry?.elements.has(instance)) {
      entry.elements.delete(instance);
    }
  }

  /**
   * Remove all UIElements associated with a particular cell from the registry.
   *
   * Doesn't destroy or unmount HTML elements, just removes associated state
   * from the registry.
   *
   * @param cellId - stringified cellId
   */
  public removeElementsByCell(cellId: CellId) {
    const prefix = `${cellId}-`;
    for (const objectId of this.entries.keys()) {
      if (
        objectId.startsWith(prefix) &&
        objectId.indexOf("-", prefix.length) === -1
      ) {
        this.entries.delete(objectId);
      }
    }
  }

  /**
   * Get the value of a registered UIElement.
   *
   * @param objectId - id of the UIElement
   * @returns the value for `objectId`, or `undefined` if the object was not found.
   */
  public lookupValue(objectId: UIElementId): ValueType {
    const entry = this.entries.get(objectId);
    return entry === undefined ? undefined : entry.value;
  }

  public pendingCloneEdit(id: UIElementId) {
    return this.entries.get(id)?.cloneEdit?.token;
  }

  public rejectCloneEdit(id: UIElementId, token: string) {
    const entry = this.entries.get(id);
    if (entry?.cloneEdit?.token === token) {
      const { confirmed } = entry.cloneEdit;
      delete entry.cloneEdit;
      this.syncModelValue(id, confirmed);
    }
  }

  public discardCloneEdits(modelId?: string) {
    for (const [id, entry] of this.entries) {
      const edit = entry.cloneEdit;
      if (edit && (modelId === undefined || edit.modelId === modelId)) {
        this.rejectCloneEdit(id, edit.token);
      }
    }
  }

  public confirmCloneEdit(message: unknown, modelId: string, value: ValueType) {
    if (
      !message ||
      typeof message !== "object" ||
      !("type" in message) ||
      message.type !== "marimo.clone.confirmed" ||
      !("objectId" in message) ||
      typeof message.objectId !== "string" ||
      !("edit" in message)
    ) {
      return;
    }
    const id = message.objectId as UIElementId;
    const entry = this.entries.get(id);
    if (
      entry?.cloneEdit?.modelId === modelId &&
      entry.cloneEdit.token === message.edit
    ) {
      delete entry.cloneEdit;
      this.syncModelValue(id, value);
    }
  }

  /** Update parent drafts and mounted views without sending a saved value back to Python. */
  public syncModelValue(objectId: UIElementId, value: ValueType): void {
    const entry = this.entries.get(objectId);
    if (entry?.cloneEdit) {
      entry.cloneEdit.confirmed = value;
      return;
    }
    if (!entry || dequal(entry.value, value)) {
      return;
    }
    updateViews(entry, value, { notifyParents: true });
  }

  public broadcastMessage(
    objectId: UIElementId,
    message: unknown,
    buffers: readonly DataView[],
  ): void {
    const entry = this.entries.get(objectId);
    if (entry === undefined) {
      Logger.warn("UIElementRegistry missing entry", objectId);
      return;
    }

    // Kernel-initiated value update — push into DOM elements without
    // dispatching MarimoValueReadyEvent to avoid a round-trip.
    if (isUIValueUpdateMessage(message)) {
      updateViews(entry, message.value);
      return;
    }

    entry.elements.forEach((element) => {
      element.dispatchEvent(
        MarimoIncomingMessageEvent.create({
          bubbles: false, // only the intended target gets the message
          composed: true,
          detail: {
            objectId: objectId,
            message: message,
            buffers: buffers,
          },
        }),
      );
    });
  }

  /**
   * Broadcast `value` to instances of the component with id `objectId`
   *
   * Additionally, sends a message to alert the app that an object has a new
   * value that should be sent to the kernel.
   *
   * @param initiator - child element that initiated the broadcast
   * @param objectId - id of the UIElement
   * @param value - value to broadcast
   */
  public broadcastValueUpdate(
    initiator: HTMLElement,
    objectId: UIElementId,
    value: ValueType,
  ): void {
    const entry = this.entries.get(objectId);
    if (entry === undefined) {
      Logger.warn("UIElementRegistry missing entry", objectId);
    } else {
      if (initiator.parentElement?.hasAttribute("data-model-clone")) {
        entry.cloneEdit = {
          token: generateUUID(),
          modelId: initiator.parentElement.dataset.modelId,
          confirmed: entry.cloneEdit ? entry.cloneEdit.confirmed : entry.value,
        };
      }
      updateViews(entry, value, { initiator });

      document.dispatchEvent(
        MarimoValueReadyEvent.create({
          bubbles: true,
          composed: true,
          detail: {
            objectId: objectId,
          },
        }),
      );
    }
  }
}

export const UI_ELEMENT_REGISTRY = UIElementRegistry.INSTANCE;
