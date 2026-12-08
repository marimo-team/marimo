/* Copyright 2026 Marimo. All rights reserved. */

import { Chat } from "@ai-sdk/react";
import { EditorView } from "@codemirror/view";
import {
  CircleCheckIcon,
  Loader2Icon,
  SparklesIcon,
  XIcon,
} from "lucide-react";
import React, {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import useEvent from "react-use-event-hook";
import CodeMirrorMerge from "react-codemirror-merge";
import { DefaultChatTransport } from "ai";
import { Button } from "@/components/ui/button";
import { customPythonLanguageSupport } from "@/core/codemirror/language/languages/python";

import "./merge-editor.css";
import { storePrompt } from "@marimo-team/codemirror-ai";
import type { ReactCodeMirrorRef } from "@uiw/react-codemirror";
import { useAtom, useAtomValue, useStore } from "jotai";
import { AIModelDropdown } from "@/components/ai/ai-model-dropdown";
import {
  AddContextButton,
  SendButton,
} from "@/components/chat/chat-components";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Tooltip } from "@/components/ui/tooltip";
import { toast } from "@/components/ui/use-toast";
import {
  CELL_COMPLETION_DATA_TYPE,
  cellCompletionSchema,
  type CompletionUIMessage,
} from "@/core/ai/completion-output";
import { type AiCompletionCell, includeOtherCellsAtom } from "@/core/ai/state";
import type { CellId } from "@/core/cells/ids";
import { getCodes } from "@/core/codemirror/copilot/getCodes";
import type { LanguageAdapterType } from "@/core/codemirror/language/types";
import { selectAllText } from "@/core/codemirror/utils";
import { useRuntimeManager } from "@/core/runtime/config";
import { aiEditModelAtom } from "@/core/ai/config";
import { checkAiEditDependencies } from "@/core/ai/edit-dependencies";
import { Logger } from "@/utils/Logger";
import type { RuntimeManager } from "@/core/runtime/runtime";
import type { AiCompletionRequest } from "@/core/network/types";
import { useTheme } from "@/theme/useTheme";
import { cn } from "@/utils/cn";
import { prettyError } from "@/utils/errors";
import { focusCell } from "../navigation/focus-utils";
import { PromptInput } from "./prompt-input";
import {
  AcceptCompletionButton,
  AI_EDIT_ACTION_LABELS,
  createAiCompletionOnKeydown,
  RejectCompletionButton,
} from "./completion-handlers";
import { addContextCompletion, getAICompletionBody } from "./completion-utils";
import { useStagedAICell } from "@/core/ai/staged-cells";

const Original = CodeMirrorMerge.Original;
const Modified = CodeMirrorMerge.Modified;

interface Props {
  cellId: CellId;
  aiCompletionCell: AiCompletionCell | null;
  currentCode: string;
  currentLanguageAdapter: LanguageAdapterType | undefined;
  onChange: (code: string) => void;
  close: () => void;
  focusEditor: () => void;
  runCell: () => void;
  outputArea?: "above" | "below";
  children: React.ReactNode;
}

const baseExtensions = [customPythonLanguageSupport(), EditorView.lineWrapping];

export const AiCompletionEditor: React.FC<Props> = ({
  cellId,
  aiCompletionCell,
  currentCode,
  currentLanguageAdapter,
  onChange,
  close,
  focusEditor,
  runCell,
  outputArea = "below",
  children,
}) => {
  const stagedCell = useStagedAICell(cellId);
  const previousCode =
    stagedCell?.type === "update_cell" ? stagedCell.previousCode : undefined;

  const [completion, setCompletion] = useState<string | null>(null);
  const hasCompletion = completion !== null;
  const [isLoading, setIsLoading] = useState(false);
  const [showInputPrompt, setShowInputPrompt] = useState(false);
  const request = useRef<Chat<CompletionUIMessage> | null>(null);
  const chatId = useRef<string>(undefined);
  const restoreFocus = useRef(false);
  const inputRef = useRef<ReactCodeMirrorRef>(null);

  useEffect(() => {
    return () => {
      const chat = request.current;
      request.current = null;
      void chat?.stop();
    };
  }, []);

  const complete = useEvent(
    async (
      prompt: string,
      includeOtherCells: boolean,
      runtime: RuntimeManager,
    ) => {
      if (request.current) {
        return;
      }

      const body = {
        ...getAICompletionBody({
          input: prompt,
          includeOtherCode: includeOtherCells ? getCodes(currentCode) : "",
        }),
        prompt,
        code: currentCode,
        language: currentLanguageAdapter ?? "python",
      } satisfies AiCompletionRequest;

      // A request can finish while another cell owns the prompt.
      const chat = new Chat<CompletionUIMessage>({
        id: chatId.current,
        transport: new DefaultChatTransport({
          api: runtime.getAiURL("completion").toString(),
          headers: () => runtime.headers(),
          prepareSendMessagesRequest: ({ body, id }) => ({
            body: { ...body, id },
          }),
        }),
        onData: (part) => {
          if (
            request.current === chat &&
            part.type === CELL_COMPLETION_DATA_TYPE
          ) {
            const completion = cellCompletionSchema.parse(part.data);
            setCompletion(completion.code.trimEnd());
          }
        },
        onError: (error) => {
          if (request.current === chat) {
            setCompletion(null);
            toast({
              title: "Completion failed",
              description: prettyError(error),
            });
          }
        },
        onFinish: ({ isAbort, isDisconnect, isError, finishReason }) => {
          if (
            request.current === chat &&
            (isAbort || isDisconnect || isError || finishReason !== "stop")
          ) {
            setCompletion(null);
          }
        },
      });
      chatId.current = chat.id;
      request.current = chat;
      setCompletion(null);
      setIsLoading(true);

      await chat.sendMessage({ text: prompt }, { body }).finally(() => {
        if (request.current === chat) {
          request.current = null;
          setIsLoading(false);
        }
      });
    },
  );

  const stop = () => {
    const chat = request.current;
    request.current = null;
    setCompletion(null);
    setIsLoading(false);
    void chat?.stop();
  };

  const closeAndFocusEditor = () => {
    restoreFocus.current = true;
    close();
  };

  // Wait until the prompt leaves the DOM to restore focus.
  useLayoutEffect(() => {
    if (!aiCompletionCell && restoreFocus.current) {
      restoreFocus.current = false;
      if (previousCode !== undefined) {
        focusCell(cellId);
      } else {
        focusEditor();
      }
    }
  }, [aiCompletionCell, cellId, focusEditor, previousCode]);

  const handleAccept = () => {
    if (!hasCompletion) {
      return;
    }
    onChange(completion);
    setCompletion(null);
    closeAndFocusEditor();
  };

  const showInput = Boolean(
    aiCompletionCell &&
    (!aiCompletionCell.triggerImmediately || showInputPrompt),
  );
  const handleReject = () => {
    stop();
    setShowInputPrompt(true);
    if (showInput) {
      inputRef.current?.view?.focus();
    }
  };

  const comparison = renderCompletionComparison(
    currentCode,
    aiCompletionCell ? completion : null,
    previousCode,
    onChange,
  );
  const showBanner = hasCompletion || isLoading;
  const completionBanner = aiCompletionCell?.triggerImmediately && (
    <div
      className={cn(
        "w-full bg-(--cm-background) flex justify-center transition-all duration-300 ease-in-out overflow-hidden",
        showBanner
          ? "max-h-20 opacity-100 translate-y-0"
          : "max-h-0 opacity-0 -translate-y-2",
      )}
    >
      {showBanner && (
        <CompletionBanner
          status={isLoading ? "loading" : "generated"}
          onAccept={handleAccept}
          onReject={handleReject}
          showInputPrompt={showInputPrompt}
          setShowInputPrompt={setShowInputPrompt}
          runCell={runCell}
          className="mt-4 mb-3 w-lg"
        />
      )}
    </div>
  );

  return (
    <div
      data-ai-input-open={showInput}
      className="flex flex-col w-full rounded-[inherit]"
    >
      {aiCompletionCell && (
        <AiCompletionPrompt
          target={aiCompletionCell}
          inputRef={inputRef}
          showInput={showInput}
          complete={complete}
          hasCompletion={hasCompletion}
          isLoading={isLoading}
          stop={stop}
          onAccept={handleAccept}
          onReject={handleReject}
          onClose={() => {
            stop();
            closeAndFocusEditor();
          }}
          runCell={runCell}
        />
      )}
      {outputArea === "above" && completionBanner}
      {comparison}
      <div hidden={comparison !== null}>{children}</div>
      {outputArea === "below" && completionBanner}
    </div>
  );
};

function renderCompletionComparison(
  currentCode: string,
  proposal: string | null,
  previousCode: string | undefined,
  onChange: (code: string) => void,
) {
  if (proposal !== null) {
    return (
      <CompletionComparison
        originalCode={currentCode}
        modifiedCode={proposal}
        onChange={onChange}
      />
    );
  }
  if (previousCode !== undefined) {
    return (
      <CompletionComparison
        originalCode={previousCode}
        modifiedCode={currentCode}
      />
    );
  }
  return null;
}

function CompletionComparison({
  originalCode,
  modifiedCode,
  onChange,
}: {
  originalCode: string;
  modifiedCode: string;
  onChange?: (code: string) => void;
}) {
  const { theme } = useTheme();
  return (
    <CodeMirrorMerge className="cm" theme={theme}>
      <Original
        onChange={onChange}
        editable={onChange !== undefined}
        readOnly={onChange === undefined}
        value={originalCode}
        extensions={baseExtensions}
      />
      <Modified
        value={modifiedCode}
        editable={false}
        readOnly={true}
        extensions={baseExtensions}
      />
    </CodeMirrorMerge>
  );
}

function AiCompletionPrompt({
  target,
  inputRef,
  showInput,
  complete,
  hasCompletion,
  isLoading,
  stop,
  onAccept: handleAcceptCompletion,
  onReject: handleDeclineCompletion,
  onClose,
  runCell,
}: {
  target: AiCompletionCell;
  inputRef: React.RefObject<ReactCodeMirrorRef | null>;
  showInput: boolean;
  complete: (
    prompt: string,
    includeOtherCells: boolean,
    runtime: RuntimeManager,
  ) => Promise<void>;
  hasCompletion: boolean;
  isLoading: boolean;
  stop: () => void;
  onAccept: () => void;
  onReject: () => void;
  onClose: () => void;
  runCell: () => void;
}) {
  const [includeOtherCells, setIncludeOtherCells] = useAtom(
    includeOtherCellsAtom,
  );
  const includeOtherCellsCheckboxId = useId();
  const runtime = useRuntimeManager();
  const editModel = useAtomValue(aiEditModelAtom);
  const store = useStore();
  const [draft, setDraft] = useState<{
    target: AiCompletionCell;
    text: string;
  }>();
  const input =
    draft?.target === target ? draft.text : (target.initialPrompt ?? "");
  const setInput = useEvent((text: string) => setDraft({ target, text }));
  const submit = useEvent((prompt: string) => {
    void complete(prompt, includeOtherCells, runtime);
  });

  useEffect(() => {
    if (showInput) {
      void checkAiEditDependencies(store).catch(Logger.error);
    }
  }, [showInput, editModel, store]);

  useEffect(() => {
    const { initialPrompt, triggerImmediately } = target;
    if (triggerImmediately && initialPrompt) {
      const timer = setTimeout(() => submit(initialPrompt), 100);
      return () => clearTimeout(timer);
    }
  }, [target, submit]);

  useEffect(() => {
    const prompt = inputRef.current;
    if (!showInput || prompt?.view?.hasFocus) {
      return;
    }
    const timer = setTimeout(() => {
      const view = inputRef.current?.view;
      if (view && !view.hasFocus) {
        view.focus();
        selectAllText(view);
      }
    }, 100);
    const cancel = () => clearTimeout(timer);
    prompt?.editor?.addEventListener("focusin", cancel, { once: true });
    return () => {
      cancel();
      prompt?.editor?.removeEventListener("focusin", cancel);
    };
  }, [target, showInput, inputRef]);

  const handleSubmit = () => submit(input);

  const completionButtons = (
    <>
      <AcceptCompletionButton
        isLoading={isLoading}
        onAccept={handleAcceptCompletion}
        size="xs"
        multipleCompletions={false}
        label={AI_EDIT_ACTION_LABELS.accept}
        acceptShortcut="Mod-↵"
        runCell={runCell}
      />
      <RejectCompletionButton
        onDecline={handleDeclineCompletion}
        size="xs"
        multipleCompletions={false}
        label={AI_EDIT_ACTION_LABELS.decline}
        declineShortcut="Shift-Mod-Delete"
      />
    </>
  );

  return (
    <div
      className={cn(
        "flex items-center gap-2 px-3 transition-all rounded-[inherit] rounded-b-none duration-300",
        showInput && "max-h-[400px] border-b min-h-11 visible",
        !showInput && "max-h-0 min-h-0 invisible",
      )}
    >
      <SparklesIcon className="text-(--blue-10) shrink-0" size={16} />
      <PromptInput
        inputRef={inputRef}
        className="h-full my-0 py-2 flex items-center"
        onClose={onClose}
        value={input}
        onChange={setInput}
        onSubmit={() => {
          if (!isLoading) {
            if (inputRef.current?.view) {
              storePrompt(inputRef.current.view);
            }
            handleSubmit();
          }
        }}
        onKeyDown={createAiCompletionOnKeydown({
          handleAcceptCompletion,
          handleDeclineCompletion,
          isLoading,
          hasCompletion,
        })}
      />

      <div className="-mr-1.5 py-1.5">
        <div className="flex flex-row items-center justify-end gap-0.5">
          <SendButton
            isLoading={isLoading}
            onStop={stop}
            onSendClick={handleSubmit}
            isEmpty={!input.trim()}
            showStopLabel={true}
          />
          <AddContextButton
            handleAddContext={() => addContextCompletion(inputRef)}
            isLoading={isLoading}
          />
          <AIModelDropdown
            triggerClassName="h-7 text-xs"
            iconSize="small"
            forRole="edit"
            displayIconOnly={true}
            placeholder="Edit model"
          />
        </div>
        {hasCompletion && (
          <div className="mt-1 flex items-center gap-1">
            {completionButtons}
          </div>
        )}
      </div>

      <div className="h-full w-px bg-border mx-2" />
      <Tooltip content="Include code from other cells">
        <div className="flex flex-row items-start gap-1 overflow-hidden">
          <Checkbox
            data-testid="include-other-cells-checkbox"
            id={includeOtherCellsCheckboxId}
            checked={includeOtherCells}
            onCheckedChange={(checked) =>
              setIncludeOtherCells(Boolean(checked))
            }
          />
          <Label
            htmlFor={includeOtherCellsCheckboxId}
            className="text-muted-foreground text-xs whitespace-nowrap ellipsis"
          >
            All code
          </Label>
        </div>
      </Tooltip>
      <Button
        aria-label="Discard AI completion"
        data-testid="decline-completion-button"
        variant="text"
        size="icon"
        disabled={isLoading}
        onClick={onClose}
      >
        <XIcon className="text-(--red-10)" size={16} />
      </Button>
    </div>
  );
}

interface CompletionBannerProps {
  status: "loading" | "generated";
  onAccept: () => void;
  onReject: () => void;
  showInputPrompt: boolean;
  setShowInputPrompt: (show: boolean) => void;
  runCell: () => void;
  className?: string;
}

const CompletionBanner: React.FC<CompletionBannerProps> = ({
  status,
  onAccept,
  onReject,
  className,
  showInputPrompt,
  setShowInputPrompt,
  runCell,
}) => {
  const isLoading = status === "loading";

  return (
    <div
      className={cn(
        "flex flex-row items-center gap-6 rounded-md py-2 px-2.5 text-sm border border-border bg-(--gray-2) dark:bg-(--gray-3)",
        className,
      )}
    >
      <div className="flex flex-row items-center gap-2">
        {isLoading ? (
          <Loader2Icon
            className="animate-spin text-blue-600 mb-px"
            size={15}
            strokeWidth={2}
            aria-label="Generating fix"
          />
        ) : (
          <CircleCheckIcon
            className="text-green-600 mb-px"
            size={15}
            strokeWidth={2}
            aria-label="Fix generated"
          />
        )}

        <p className="transition-opacity duration-200 text-muted-foreground">
          {isLoading ? "Generating fix..." : "Showing fix"}
        </p>
      </div>

      <div className="flex flex-row items-center gap-1">
        <Label
          htmlFor="show-input-prompt"
          className="text-muted-foreground text-xs whitespace-nowrap ellipsis"
        >
          Show prompt
        </Label>
        <Switch
          checked={showInputPrompt}
          onCheckedChange={setShowInputPrompt}
          size="xs"
        />
      </div>

      <div className="flex flex-row items-center gap-2 ml-auto">
        <AcceptCompletionButton
          isLoading={isLoading}
          onAccept={onAccept}
          size="xs"
          label={AI_EDIT_ACTION_LABELS.accept}
          runCell={runCell}
        />
        <RejectCompletionButton
          onDecline={onReject}
          size="xs"
          label={AI_EDIT_ACTION_LABELS.decline}
        />
      </div>
    </div>
  );
};
