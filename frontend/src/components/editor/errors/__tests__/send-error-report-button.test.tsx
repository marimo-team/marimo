/* Copyright 2026 Marimo. All rights reserved. */
// @vitest-environment jsdom

import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { atom, createStore, Provider } from "jotai";
import type React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MockExecutions } from "@/__mocks__/executions";
import { MockNotebook } from "@/__mocks__/notebook";
import { cellId } from "@/__tests__/branded";
import { PAIR_CONFIG } from "@/__tests__/fixtures/pair-config";
import { TooltipProvider } from "@/components/ui/tooltip";
import { toast } from "@/components/ui/use-toast";
import type { Attachment } from "@/core/notebook/attachments";
import { notebookAtom } from "@/core/cells/cells";
import {
  type CellOutputMessage,
  type ErrorMessageOutput,
  ERROR_MESSAGE_INSTRUCTIONS,
} from "@/core/cells/error-report";
import { pairConfigAtom } from "@/core/config/pair";
import { readExport } from "@/core/cells/session";
import { cellOutputView, useCellOutput } from "@/core/executions";
import {
  cell,
  document as documentOf,
  withCells,
} from "@/core/notebook/document/__tests__/fixtures";
import type { MarimoError } from "@/core/kernel/messages";
import { activeNotebookReplicaAtom } from "@/core/session/active-notebook";
import { createEditorBackend } from "@/core/session/backend";
import { Deferred } from "@/utils/Deferred";
import { MarimoErrorOutput } from "../../output/MarimoErrorOutput";
import { MarimoTracebackOutput } from "../../output/MarimoTracebackOutput";
import { OutputRenderer } from "../../Output";
import { SendErrorReportButton } from "../send-error-report-button";

vi.mock("@/components/ui/use-toast", () => ({ toast: vi.fn() }));
vi.mock("@/components/editor/chrome/wrapper/useOpenAiAssistant", () => ({
  useOpenAiAssistant: () => vi.fn(),
}));

const CELL_ID = cellId("test-cell");
const attachmentsAtom = atom<Attachment[]>([]);

const AGENT: Attachment = {
  id: "a1",
  kind: "agent",
  name: "Pi",
  created_at: "2026-10-14T00:00:00Z",
  notebook_id: "nb-test",
  identity: "pi-thread",
};
const OTHER_AGENT: Attachment = {
  ...AGENT,
  id: "a2",
  identity: "claude-thread",
  name: "Claude Code",
};
const NOTEBOOK_URL = "http://localhost/prefix/api/marimo/v1/notebooks/nb-test";
const fetch =
  vi.fn<(url: RequestInfo | URL, init?: RequestInit) => Promise<Response>>();
const MESSAGE = "df is not defined";
const CODE = "df.head()";
const REPORT: CellOutputMessage<ErrorMessageOutput> = {
  type: "cell-output",
  cell_id: CELL_ID,
  code: CODE,
  output: {
    type: "error",
    instructions: ERROR_MESSAGE_INSTRUCTIONS,
    message: MESSAGE,
  },
};
const ERRORS: MarimoError[] = [
  {
    type: "exception",
    exception_type: "NameError",
    raising_cell: null,
    msg: MESSAGE,
    traceback: null,
  },
];

function renderButton({
  preview = true,
  attachments = [AGENT],
  canEmit = true,
  content = <SendErrorReportButton getContent={() => REPORT} />,
}: {
  preview?: boolean;
  attachments?: Attachment[];
  canEmit?: boolean;
  content?: React.ReactNode;
} = {}) {
  const store = createStore();
  store.set(pairConfigAtom, { ...PAIR_CONFIG, hostEnabled: preview });
  store.set(attachmentsAtom, attachments);
  const backend = createEditorBackend({
    static: false,
    snapshot: null,
    transportType: "websocket",
    url: () => "ws://localhost/ws",
    headers: () => ({ "Marimo-Server-Token": "test-token" }),
    notebookUrl: (id) => new URL(id, new URL(".", NOTEBOOK_URL)),
    waitUntilReady: async () => undefined,
    checkHealth: async () => true,
  });
  const seed = (...args: Parameters<typeof MockExecutions.seed>) => {
    const replica = MockExecutions.seed(...args);
    store.set(replica.backendAtom, backend);
    store.set(replica.notebookAtom, {
      ...MockExecutions.notebook("nb-test"),
      operations: canEmit ? ["notebook.emit"] : [],
    });
    store.set(activeNotebookReplicaAtom, { ...replica, attachmentsAtom });
    return replica;
  };
  seed(store, []);
  const wrapper = ({ children }: { children: React.ReactNode }) => (
    <Provider store={store}>
      <TooltipProvider>{children}</TooltipProvider>
    </Provider>
  );
  return { store, seed, ...render(content, { wrapper }) };
}

function send() {
  fireEvent.click(screen.getByRole("button", { name: "Send error to agent" }));
}

function openRecipients() {
  fireEvent.keyDown(
    screen.getByRole("button", { name: "Send error to agent" }),
    {
      key: "Enter",
    },
  );
}

async function lastRequest() {
  const [url, init] = await waitFor(() => {
    expect(fetch).toHaveBeenCalled();
    return fetch.mock.lastCall!;
  });
  return new Request(url, init);
}

async function sentEvent() {
  return (await lastRequest()).json();
}

function errorEvent(message: unknown, to: string | null = AGENT.identity) {
  return {
    type: "marimo.agents.message.v1",
    data: { message, to, sender: "marimo error report" },
  };
}

describe("SendErrorReportButton", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.stubGlobal("fetch", fetch);
    fetch
      .mockReset()
      .mockImplementation(async () => new Response(null, { status: 204 }));
    vi.mocked(toast).mockReturnValue({
      id: "notice",
      dismiss: vi.fn(),
      update: vi.fn(),
      upsert: vi.fn(),
    });
  });
  afterEach(() => vi.unstubAllGlobals());

  it("hides when host is disabled without building content", () => {
    const getContent = vi.fn(() => REPORT);
    expect(
      renderButton({
        preview: false,
        content: <SendErrorReportButton getContent={getContent} />,
      }).container,
    ).toBeEmptyDOMElement();
    expect(getContent).not.toHaveBeenCalled();
  });

  it.each([
    { attachments: [] },
    { attachments: [{ ...AGENT, kind: "client" }] },
    {
      attachments: [
        { ...AGENT, identity: null },
        { ...AGENT, id: "a2", identity: "" },
      ],
    },
    { canEmit: false },
  ])("hides without a recipient or emit capability: %j", (options) => {
    const getContent = vi.fn(() => REPORT);
    renderButton({
      ...options,
      content: <SendErrorReportButton getContent={getContent} />,
    });
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(getContent).not.toHaveBeenCalled();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("publishes to the selected identity after removing duplicate and anonymous attachments", async () => {
    const getContent = vi.fn(() => REPORT);
    renderButton({
      attachments: [
        AGENT,
        { ...AGENT, id: "anon", identity: null },
        OTHER_AGENT,
        { ...AGENT, id: "duplicate", name: "Later Pi" },
      ],
      content: <SendErrorReportButton getContent={getContent} />,
    });
    openRecipients();
    expect(
      screen.getAllByRole("menuitem").map((item) => item.textContent),
    ).toEqual(["Pi", "Claude Code", "Send to all agents"]);
    expect(getContent).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("menuitem", { name: "Claude Code" }));
    const request = await lastRequest();
    expect(request.url).toBe(`${NOTEBOOK_URL}/emit`);
    expect(request.method).toBe("POST");
    expect(request.headers.get("Marimo-Server-Token")).toBe("test-token");
    expect(request.headers.get("Idempotency-Key")).toMatch(/^[\da-f-]{36}$/);
    expect(await request.json()).toEqual(
      errorEvent(REPORT, OTHER_AGENT.identity),
    );
    await waitFor(() =>
      expect(toast).toHaveBeenCalledWith({
        title: "Sent",
        duration: 3000,
      }),
    );
    expect(fetch).toHaveBeenCalledOnce();
    expect(getContent).toHaveBeenCalledOnce();
  });

  it("distinguishes agents whose names and ID suffixes match", async () => {
    renderButton({
      attachments: [
        { ...AGENT, name: "Lens", identity: "lens-a-thread" },
        { ...OTHER_AGENT, name: "Lens", identity: "lens-b-thread" },
      ],
    });
    openRecipients();
    expect(
      screen.getByRole("menuitem", { name: "Lens (lens-a-thread)" }),
    ).toBeVisible();
    fireEvent.click(
      screen.getByRole("menuitem", { name: "Lens (lens-b-thread)" }),
    );
    expect(await sentEvent()).toEqual(errorEvent(REPORT, "lens-b-thread"));
  });

  it("publishes a broadcast with a null recipient", async () => {
    renderButton({ attachments: [AGENT, OTHER_AGENT] });
    openRecipients();
    fireEvent.click(
      screen.getByRole("menuitem", { name: "Send to all agents" }),
    );
    expect(await sentEvent()).toEqual(errorEvent(REPORT, null));
  });

  it("prevents duplicate sends while a request is pending", async () => {
    const deferred = new Deferred<Response>();
    fetch.mockReturnValue(deferred.promise);
    renderButton();
    send();
    expect(screen.getByRole("button")).toBeDisabled();
    send();
    expect(fetch).toHaveBeenCalledOnce();
    expect(toast).not.toHaveBeenCalled();
    await act(async () =>
      deferred.resolve(new Response(null, { status: 204 })),
    );
    expect(screen.getByRole("button")).toBeEnabled();
    expect(toast).toHaveBeenCalledWith({ title: "Sent", duration: 3000 });
  });

  it("hides the button after the last agent disconnects", () => {
    const { store } = renderButton();
    act(() => store.set(attachmentsAtom, []));
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it.each(["host", "network"])(
    "shows a %s error and permits a new send",
    async (failure) => {
      const detail = "Publication failed";
      if (failure === "host") {
        fetch.mockResolvedValueOnce(
          new Response(
            JSON.stringify({
              type: "urn:marimo:problem:internal",
              title: "Internal error",
              status: 500,
              detail,
            }),
            {
              status: 500,
              headers: { "Content-Type": "application/problem+json" },
            },
          ),
        );
      } else {
        fetch.mockRejectedValueOnce(new Error(detail));
      }
      renderButton();
      send();
      const failedId = (await lastRequest()).headers.get("Idempotency-Key");
      await waitFor(() =>
        expect(toast).toHaveBeenCalledWith({
          variant: "danger",
          title: "Could not send error",
          description: detail,
          duration: 5000,
        }),
      );
      expect(toast).toHaveBeenCalledOnce();
      expect(screen.getByRole("button")).toBeEnabled();
      send();
      await waitFor(() =>
        expect(toast).toHaveBeenCalledWith({
          title: "Sent",
          duration: 3000,
        }),
      );
      expect(fetch).toHaveBeenCalledTimes(2);
      const request = await lastRequest();
      expect(request.headers.get("Idempotency-Key")).not.toBe(failedId);
      expect(await request.json()).toEqual(errorEvent(REPORT));
    },
  );

  it("accepts 65,536 encoded bytes, including UTF-8, quotes, and escapes", async () => {
    const message = `${"é".repeat(32_766)}\n`;
    renderButton({
      content: <SendErrorReportButton getContent={() => message} />,
    });
    send();
    expect(await sentEvent()).toEqual(errorEvent(message));
  });

  it("rejects 65,537 encoded bytes before publication", async () => {
    const message = `${"é".repeat(32_766)}\na`;
    renderButton({
      content: <SendErrorReportButton getContent={() => message} />,
    });
    send();
    expect(toast).toHaveBeenCalledWith({
      variant: "danger",
      title: "Could not send error",
      description: "The report exceeds 65,536 bytes as JSON.",
      duration: 5000,
    });
    expect(fetch).not.toHaveBeenCalled();
    expect(screen.getByRole("button")).toBeEnabled();
  });

  it("sends captured code and full traceback from the error output", async () => {
    const traceback = "<pre>Traceback\nNameError: df is not defined</pre>";
    renderButton({
      content: (
        <OutputRenderer
          cellId={CELL_ID}
          message={{
            channel: "marimo-error",
            mimetype: "application/vnd.marimo+error",
            code: CODE,
            data: [{ ...ERRORS[0], traceback }],
          }}
        />
      ),
    });
    send();
    expect(await sentEvent()).toEqual(
      errorEvent({
        ...REPORT,
        output: {
          type: "error",
          instructions: ERROR_MESSAGE_INSTRUCTIONS,
          message: MESSAGE,
          traceback: "Traceback\nNameError: df is not defined",
        },
      }),
    );
  });

  it("sends a formatter error beside a normal main output", async () => {
    const { store, seed } = renderButton({
      content: (
        <OutputRenderer
          cellId={CELL_ID}
          message={{
            channel: "stderr",
            mimetype: "application/vnd.marimo+traceback",
            code: CODE,
            data: "<pre>Traceback\nValueError: bad &lt;value&gt;</pre>",
          }}
        />
      ),
    });
    store.set(
      notebookAtom,
      MockNotebook.notebookState({
        cellData: { [CELL_ID]: { code: "later edit" } },
      }),
    );
    seed(store, [
      MockExecutions.shown(CELL_ID, {
        mimetype: "text/plain",
        data: "<Broken formatter>",
      }),
    ]);
    send();
    expect(await sentEvent()).toEqual(
      errorEvent({
        ...REPORT,
        output: {
          type: "error",
          instructions: ERROR_MESSAGE_INSTRUCTIONS,
          message: "ValueError: bad <value>",
          traceback: "Traceback\nValueError: bad <value>",
        },
      }),
    );
  });

  it("sends plain code-mode traceback text without parsing it as HTML", async () => {
    const traceback =
      '  File "<cell>", line 1\nValueError: bad <value> & <other>';
    renderButton({
      content: (
        <OutputRenderer
          cellId={CELL_ID}
          message={{
            channel: "stderr",
            mimetype: "application/vnd.marimo+traceback",
            traceback_format: "text",
            code: CODE,
            data: traceback,
          }}
        />
      ),
    });
    expect(screen.getByText(/ValueError: bad <value>/)).toHaveTextContent(
      "<cell>",
    );
    send();
    expect(await sentEvent()).toEqual(
      errorEvent({
        ...REPORT,
        output: {
          type: "error",
          instructions: ERROR_MESSAGE_INSTRUCTIONS,
          message: "ValueError: bad <value> & <other>",
          traceback,
        },
      }),
    );
  });

  it("sends the restored exception type and complete traceback", async () => {
    const { snapshot } = readExport({
      session: {
        version: "1",
        metadata: { marimo_version: "1", script_metadata_hash: null },
        cells: [
          {
            id: CELL_ID,
            code_hash: "h",
            console: [],
            outputs: [
              {
                type: "error",
                ename: "ValueError",
                evalue: "cached failure",
                traceback: [
                  "<pre>Traceback",
                  "  failed()\n",
                  "ValueError: cached failure</pre>",
                ],
                code: CODE,
              },
            ],
          },
        ],
      },
      notebook: {
        version: "1",
        metadata: { marimo_version: "1" },
        cells: [
          { id: CELL_ID, code: CODE, code_hash: "h", name: null, config: {} },
        ],
      },
      filename: null,
      appConfig: {},
    });
    const message = cellOutputView(
      {
        ...MockExecutions.inputs(
          (snapshot?.results ?? []).flatMap(({ execution, output }) =>
            output === null ? [execution] : [execution, output],
          ),
        ),
        cleared: new Map(),
        cells: new Map(snapshot?.cells.map((cell) => [cell.id, cell])),
      },
      CELL_ID,
    );
    expect(message).not.toBeNull();
    renderButton({
      content: message && <OutputRenderer cellId={CELL_ID} message={message} />,
    });
    send();
    expect(await sentEvent()).toEqual(
      errorEvent({
        ...REPORT,
        output: {
          type: "error",
          instructions: ERROR_MESSAGE_INSTRUCTIONS,
          message: "cached failure",
          traceback: "Traceback\n  failed()\nValueError: cached failure",
        },
      }),
    );
    expect(message?.data).toEqual([
      expect.objectContaining({ exception_type: "ValueError" }),
    ]);
  });

  it("sends updated content after the error changes", async () => {
    const { rerender } = renderButton();
    const updated = {
      ...REPORT,
      output: { type: "error", message: "Another error" },
    };
    rerender(<SendErrorReportButton getContent={() => updated} />);
    send();
    expect(await sentEvent()).toEqual(errorEvent(updated));
  });

  it.each([
    "Hello agent",
    { lens: { selection: [1, 2], chart: "scatter" } },
    [1, "two"],
    null,
  ])("accepts arbitrary producer content: %j", async (content) => {
    renderButton({
      content: <SendErrorReportButton getContent={() => content} />,
    });
    send();
    expect(await sentEvent()).toEqual(errorEvent(content));
  });

  it("sends the source that raised while the host still has it", async () => {
    const confirmed = (fingerprint: string) =>
      withCells(
        documentOf(),
        {
          c1: null,
          c2: null,
          [CELL_ID]: cell(CELL_ID, CODE, { code_fingerprint: fingerprint }),
        },
        [CELL_ID],
      );
    // Render from the store so the host's changes reach the button.
    const StoreOutput = () => {
      const message = useCellOutput(CELL_ID);
      return message ? (
        <OutputRenderer cellId={CELL_ID} message={message} />
      ) : null;
    };
    const { store, seed, rerender } = renderButton({ content: <div /> });
    const replica = seed(
      store,
      [
        {
          ...MockExecutions.failed(CELL_ID, {
            name: "NameError",
            message: MESSAGE,
          }),
          code_fingerprint: "ran",
        },
      ],
      null,
      confirmed("ran"),
    );
    rerender(<StoreOutput />);
    send();
    expect(await sentEvent()).toEqual(errorEvent(REPORT));

    // Once an edit is confirmed, the source that raised is gone.
    fetch.mockClear();
    act(() => {
      store.set(replica.documentAtom, confirmed("edited"));
    });
    send();
    expect(await sentEvent()).toEqual(
      errorEvent({
        type: REPORT.type,
        cell_id: CELL_ID,
        output: REPORT.output,
      }),
    );
  });

  it("does not borrow an old console traceback for a cancelled descendant", async () => {
    const cancelled: MarimoError[] = [
      {
        type: "exception",
        exception_type: "ValueError",
        msg: "Ancestor failed",
        raising_cell: cellId("ancestor"),
        traceback: null,
      },
    ];
    const { store } = renderButton({
      content: (
        <MarimoErrorOutput cellId={CELL_ID} code="x + 1" errors={cancelled} />
      ),
    });
    store.set(
      notebookAtom,
      MockNotebook.notebookState({
        cellData: {
          [CELL_ID]: { code: "unrelated edit" },
        },
        cellRuntime: {
          [CELL_ID]: {
            embeddedConsole: [
              {
                channel: "stderr",
                mimetype: "application/vnd.marimo+traceback",
                data: "<pre>Old unrelated traceback</pre>",
                code: "older run",
              },
            ],
          },
        },
      }),
    );
    send();
    expect(await sentEvent()).toEqual(
      errorEvent({
        type: "cell-output",
        cell_id: CELL_ID,
        code: "x + 1",
        output: {
          type: "error",
          instructions: ERROR_MESSAGE_INSTRUCTIONS,
          message: "Ancestor failed",
        },
      }),
    );
  });

  it.each(["Interrupted", "Cancelled before execution", "Cancelled"] as const)(
    "shows and reports the cancellation as %s",
    async (label) => {
      renderButton({
        content: (
          <MarimoErrorOutput
            cellId={CELL_ID}
            code="slow()"
            errors={[{ type: "interruption", label }]}
          />
        ),
      });
      expect(screen.getByText(label)).toBeTruthy();
      send();
      expect(await sentEvent()).toEqual(
        errorEvent({
          type: "cell-output",
          cell_id: CELL_ID,
          code: "slow()",
          output: {
            type: "error",
            instructions: ERROR_MESSAGE_INSTRUCTIONS,
            message: label,
          },
        }),
      );
    },
  );

  it("hides error actions without a cell identity or message", () => {
    renderButton({
      content: (
        <>
          <MarimoErrorOutput cellId={undefined} errors={ERRORS} />
          <MarimoErrorOutput cellId={CELL_ID} errors={[]} />
          <MarimoTracebackOutput
            cellId={undefined}
            traceback="<pre>ValueError: bad</pre>"
          />
        </>
      ),
    });
    expect(
      screen.queryByRole("button", { name: "Send error to agent" }),
    ).not.toBeInTheDocument();
  });
});
