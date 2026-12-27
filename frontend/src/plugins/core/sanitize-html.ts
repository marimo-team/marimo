/* Copyright 2026 Marimo. All rights reserved. */
import DOMPurify, { type Config } from "dompurify";

// Keep DOMPurify's default safe URI schemes and explicitly allow supported
// custom schemes without allowing arbitrary unknown protocols.
const ALLOWED_URI_REGEXP =
  /^(?:(?:(?:f|ht)tps?|mailto|tel|callto|sms|cid|xmpp|matrix|zotero):|[^a-z]|[-a-z+.]+(?:[^-a-z+.:]|$))/i;

// preserve target=_blank https://github.com/cure53/DOMPurify/issues/317#issuecomment-912474068
// Guard for non-browser environments (e.g. Node.js in the marimo-lsp extension)
// where `document` is not available.
if (typeof document !== "undefined") {
  const TEMPORARY_ATTRIBUTE = "data-temp-href-target";
  DOMPurify.addHook("beforeSanitizeAttributes", (node) => {
    if (node.tagName === "A") {
      if (!node.hasAttribute("target")) {
        node.setAttribute("target", "_self");
      }

      if (node.hasAttribute("target")) {
        node.setAttribute(
          TEMPORARY_ATTRIBUTE,
          node.getAttribute("target") || "",
        );
      }
    }
  });

  DOMPurify.addHook("afterSanitizeAttributes", (node) => {
    if (node.tagName === "A" && node.hasAttribute(TEMPORARY_ATTRIBUTE)) {
      node.setAttribute("target", node.getAttribute(TEMPORARY_ATTRIBUTE) || "");
      node.removeAttribute(TEMPORARY_ATTRIBUTE);
      if (node.getAttribute("target") === "_blank") {
        node.setAttribute("rel", "noopener noreferrer");
      }
    }
  });
}

function sanitizationOptions(html: string): Config {
  return {
    // Default to permit HTML, SVG and MathML, this limits to HTML only
    USE_PROFILES: { html: true, svg: true, mathMl: true },
    // Allow SVG <use> elements and their href attributes, which are needed
    // for SVGs that reference <defs> (e.g., Matplotlib SVG output).
    ADD_TAGS: ["use"],
    ADD_ATTR: ["href", "xlink:href"],
    ALLOWED_URI_REGEXP,
    // glue elements like style, script or others to document.body and prevent unintuitive browser behavior in several edge-cases
    FORCE_BODY: true,
    CUSTOM_ELEMENT_HANDLING: {
      tagNameCheck: /^(marimo-[A-Za-z][\w-]*|iconify-icon)$/,
      attributeNameCheck: (name) =>
        !/^on/i.test(name) && /^[A-Za-z][\w-]*$/.test(name),
    },
    // This flag means we should sanitize such that is it safe for XML,
    // but this is only used for HTML content.
    SAFE_FOR_XML: !html.includes("marimo-mermaid"),
  };
}

export function sanitizeHtml(html: string): string {
  return DOMPurify.sanitize(html, sanitizationOptions(html));
}

/** Read text and markup from the sanitized document without reparsing in the page. */
export function sanitizeHtmlToDom(html: string): Element {
  const body = DOMPurify.sanitize(html, {
    ...sanitizationOptions(html),
    RETURN_DOM: true,
  });
  // DOMPurify returns null for documents without a body, such as framesets.
  return body ?? document.createElement("div");
}
