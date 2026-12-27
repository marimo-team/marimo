/* Copyright 2026 Marimo. All rights reserved. */
import React, {
  type PropsWithChildren,
  Suspense,
  useEffect,
  useMemo,
  useState,
} from "react";
import {
  type ImperativePanelHandle,
  Panel,
  PanelGroup,
  PanelResizeHandle,
} from "react-resizable-panels";
import { Footer } from "./footer";
import { Sidebar } from "./sidebar";
import "./app-chrome.css";
import { Tooltip } from "radix-ui";

const TooltipProvider = Tooltip.Provider;

import { useAtom, useAtomValue } from "jotai";
import { XIcon } from "lucide-react";
import useEvent from "react-use-event-hook";
import { Spinner } from "@/components/icons/spinner";
import { Button } from "@/components/ui/button";
import { ReorderableList } from "@/components/ui/reorderable-list";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { LazyActivity } from "@/components/utils/lazy-mount";
import { cellErrorCount } from "@/core/cells/cells";
import { capabilitiesAtom } from "@/core/config/capabilities";
import { aiEnabledAtom } from "@/core/config/config";
import { getFeatureFlag } from "@/core/config/feature-flag";
import { cn } from "@/utils/cn";
import { ErrorBoundary } from "../../boundary/ErrorBoundary";
import { raf2 } from "../../navigation/focus-utils";
import { ContextAwarePanel } from "../panels/context-aware-panel/context-aware-panel";
import { PanelHeaderActionsContext } from "../panels/panel-header";
import { PanelSectionProvider } from "../panels/panel-context";
import { RuntimeStatusToggle } from "../panels/runtime-status-toggle";
import { useTheme } from "@/theme/useTheme";
import {
  LazyAgentPanel,
  LazyCachePanel,
  LazyChatPanel,
  LazyDependencyGraphPanel,
  LazyDocumentationPanel,
  LazyErrorsPanel,
  LazyFileExplorerPanel,
  LazyLogsPanel,
  LazyOutlinePanel,
  LazyPackagesPanel,
  LazyScratchpadPanel,
  LazySecretsPanel,
  LazySessionPanel,
  LazySnippetsPanel,
  LazyTerminal,
  LazyTracingPanel,
  PANEL_PRELOADERS,
} from "./lazy-panels";
import { panelLayoutAtom, useChromeActions, useChromeState } from "../state";
import {
  isPanelHidden,
  PANEL_MAP,
  PANELS,
  type PanelDescriptor,
  type PanelType,
} from "../types";
import { BackendConnectionStatus } from "./footer-items/backend-status";
import { LspStatus } from "./footer-items/lsp-status";
import { PanelsWrapper } from "./panels";
import { PendingAIChangesBadge } from "./pending-ai-changes-badge";
import { useAiPanelTab } from "./useAiPanel";
import { useDependencyPanelTab } from "./useDependencyPanelTab";
import { handleDragging } from "./utils";

// Placeholder that matches the eventual xterm theme background so the
// transition into the loaded terminal is seamless rather than a blank flash.
const TerminalSkeleton: React.FC = () => {
  const { theme } = useTheme();
  const isDark = theme === "dark";
  return (
    <div
      aria-label="Loading terminal"
      role="status"
      className="w-full h-full flex items-start p-3 font-mono text-xs select-none"
      style={{
        background: isDark ? "#0f172a" : "#ffffff",
        color: isDark ? "#94a3b8" : "#64748b",
      }}
    >
      <span className="opacity-70">Starting terminal</span>
      <span className="ml-1 inline-block w-2 h-3.5 align-middle bg-current animate-pulse" />
    </div>
  );
};
export const AppChrome: React.FC<PropsWithChildren> = ({ children }) => {
  const {
    isSidebarOpen,
    isDeveloperPanelOpen,
    selectedPanel,
    selectedDeveloperPanelTab,
  } = useChromeState();
  const { setIsSidebarOpen, setIsDeveloperPanelOpen, openApplication } =
    useChromeActions();
  const sidebarRef = React.useRef<ImperativePanelHandle>(null);
  const developerPanelRef = React.useRef<ImperativePanelHandle>(null);
  const { aiPanelTab, setAiPanelTab } = useAiPanelTab();
  const { dependencyPanelTab, setDependencyPanelTab } = useDependencyPanelTab();
  const errorCount = useAtomValue(cellErrorCount);
  const [panelLayout, setPanelLayout] = useAtom(panelLayoutAtom);
  // Subscribe to capabilities to re-render when they change (e.g., terminal capability)
  const capabilities = useAtomValue(capabilitiesAtom);
  const aiEnabled = useAtomValue(aiEnabledAtom);

  // On mount, idle-preload whichever panels the user had open at last unload,
  // so the first interaction with the sidebar/dev panel doesn't hit a cold
  // chunk fetch. Runs once.
  // oxlint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => {
    const preloadOpenPanels = () => {
      if (isSidebarOpen && selectedPanel) {
        PANEL_PRELOADERS[selectedPanel]?.();
      }
      if (isDeveloperPanelOpen && selectedDeveloperPanelTab) {
        PANEL_PRELOADERS[selectedDeveloperPanelTab]?.();
      }
    };

    const canIdle =
      typeof window !== "undefined" &&
      typeof window.requestIdleCallback === "function";
    if (canIdle) {
      const handle = window.requestIdleCallback(preloadOpenPanels, {
        timeout: 2000,
      });
      return () => window.cancelIdleCallback(handle);
    }
    const handle = setTimeout(preloadOpenPanels, 300);
    return () => clearTimeout(handle);
  }, []);

  // Convert current developer panel items to PanelDescriptors
  // Filter out hidden panels (e.g., terminal when capability is not available)
  const devPanelItems = useMemo(() => {
    return panelLayout.developerPanel.flatMap((id) => {
      const panel = PANEL_MAP.get(id);
      if (!panel || isPanelHidden({ panel, capabilities, aiEnabled })) {
        return [];
      }
      return [panel];
    });
  }, [panelLayout.developerPanel, capabilities, aiEnabled]);

  const handleSetDevPanelItems = (items: PanelDescriptor[]) => {
    setPanelLayout((prev) => ({
      ...prev,
      developerPanel: items.map((item) => item.type),
    }));
  };

  const handleDevPanelReceive = (item: PanelDescriptor, fromListId: string) => {
    // Remove from the source list
    if (fromListId === "sidebar") {
      setPanelLayout((prev) => ({
        ...prev,
        sidebar: prev.sidebar.filter((id) => id !== item.type),
      }));

      // If the moved item was selected in sidebar, select the first remaining item
      if (selectedPanel === item.type) {
        const remainingSidebar = panelLayout.sidebar.filter(
          (id) => id !== item.type,
        );
        if (remainingSidebar.length > 0) {
          openApplication(remainingSidebar[0]);
        }
      }
    }

    // Select the dropped item in developer panel
    openApplication(item.type);
  };

  // Get panels available for developer panel context menu
  // Only show panels that are NOT in the sidebar
  const availableDevPanels = useMemo(() => {
    const sidebarIds = new Set(panelLayout.sidebar);
    return PANELS.filter((p) => {
      if (isPanelHidden({ panel: p, capabilities, aiEnabled })) {
        return false;
      }
      // Exclude panels that are in the sidebar
      if (sidebarIds.has(p.type)) {
        return false;
      }
      return true;
    });
  }, [panelLayout.sidebar, capabilities, aiEnabled]);

  const emitResizeEvent = useEvent(() => {
    // HACK: Unfortunately, we have to do this twice to make sure the
    // panel is fully expanded before we dispatch the resize event
    raf2(() => {
      window.dispatchEvent(new Event("resize"));
    });
  });

  // sync sidebar
  useEffect(() => {
    if (!sidebarRef.current) {
      return;
    }

    const isCurrentlyCollapsed = sidebarRef.current.isCollapsed();
    if (isSidebarOpen && isCurrentlyCollapsed) {
      sidebarRef.current.expand();
    }
    if (!isSidebarOpen && !isCurrentlyCollapsed) {
      sidebarRef.current.collapse();
    }

    // Dispatch a resize event so widgets know to resize
    emitResizeEvent();
  }, [isSidebarOpen]);

  // sync panel
  useEffect(() => {
    if (!developerPanelRef.current) {
      return;
    }

    const isCurrentlyCollapsed = developerPanelRef.current.isCollapsed();
    if (isDeveloperPanelOpen && isCurrentlyCollapsed) {
      developerPanelRef.current.expand();
    }
    if (!isDeveloperPanelOpen && !isCurrentlyCollapsed) {
      developerPanelRef.current.collapse();
    }

    // Dispatch a resize event so widgets know to resize
    emitResizeEvent();
  }, [isDeveloperPanelOpen]);

  // Auto-correct developer panel selection when the selected tab is no longer available
  useEffect(() => {
    if (!isDeveloperPanelOpen) {
      return;
    }
    const isSelectionValid = devPanelItems.some(
      (p) => p.type === selectedDeveloperPanelTab,
    );
    if (!isSelectionValid) {
      if (devPanelItems.length > 0) {
        openApplication(devPanelItems[0].type);
      } else {
        setIsDeveloperPanelOpen(false);
      }
    }
  }, [
    isDeveloperPanelOpen,
    devPanelItems,
    selectedDeveloperPanelTab,
    openApplication,
    setIsDeveloperPanelOpen,
  ]);

  const appBodyPanel = (
    <Panel id="app" key="app" className="relative h-full">
      <Suspense>{children}</Suspense>
    </Panel>
  );

  const helperResizeHandle = (
    <PanelResizeHandle
      disabled={!isSidebarOpen}
      onDragging={handleDragging}
      hitAreaMargins={{ coarse: 15, fine: 2 }}
      className={cn(
        "border-border print:hidden z-10",
        isSidebarOpen ? "resize-handle" : "resize-handle-collapsed",
        "vertical",
      )}
    />
  );

  const panelResizeHandle = (
    <PanelResizeHandle
      disabled={!isDeveloperPanelOpen}
      onDragging={handleDragging}
      className={cn(
        "border-border print:hidden z-20",
        isDeveloperPanelOpen ? "resize-handle" : "resize-handle-collapsed",
        "horizontal",
      )}
    />
  );

  const agentsEnabled = getFeatureFlag("external_agents");

  const renderAiPanel = () => {
    if (agentsEnabled && aiPanelTab === "agents") {
      return <LazyAgentPanel.Component />;
    }
    return <LazyChatPanel.Component />;
  };

  const SIDEBAR_PANELS: Record<PanelType, React.ReactNode> = {
    files: <LazyFileExplorerPanel.Component />,
    variables: <LazySessionPanel.Component />,
    dependencies: <LazyDependencyGraphPanel.Component />,
    packages: <LazyPackagesPanel.Component />,
    outline: <LazyOutlinePanel.Component />,
    documentation: <LazyDocumentationPanel.Component />,
    snippets: <LazySnippetsPanel.Component />,
    ai: renderAiPanel(),
    errors: <LazyErrorsPanel.Component />,
    scratchpad: <LazyScratchpadPanel.Component />,
    tracing: (
      <Suspense
        fallback={
          <div className="grid h-full place-items-center">
            <Spinner />
          </div>
        }
      >
        <LazyTracingPanel.Component />
      </Suspense>
    ),
    secrets: <LazySecretsPanel.Component />,
    logs: <LazyLogsPanel.Component />,
    terminal: (
      <Suspense fallback={<TerminalSkeleton />}>
        <LazyTerminal.Component
          visible={isSidebarOpen && selectedPanel === "terminal"}
          onClose={() => setIsSidebarOpen(false)}
        />
      </Suspense>
    ),
    cache: <LazyCachePanel.Component />,
  };

  const [headerActionsTarget, setHeaderActionsTarget] =
    useState<HTMLDivElement | null>(null);

  const helpPaneBody = (
    <ErrorBoundary>
      <PanelSectionProvider value="sidebar">
        <PanelHeaderActionsContext.Provider
          value={
            selectedPanel === "ai" && (!agentsEnabled || aiPanelTab === "chat")
              ? headerActionsTarget
              : null
          }
        >
          <div className="@container flex flex-col h-full flex-1 overflow-hidden mr-[-4px]">
            <div className="p-3 border-b flex shrink-0 flex-wrap justify-between items-center gap-y-1">
              {selectedPanel === "dependencies" ? (
                <div className="flex items-center justify-between flex-1">
                  <span className="text-sm text-(--slate-11) uppercase tracking-wide font-semibold">
                    Dependencies
                  </span>
                  <Tabs
                    value={dependencyPanelTab}
                    onValueChange={(value) => {
                      if (value === "minimap" || value === "graph") {
                        setDependencyPanelTab(value);
                      }
                    }}
                  >
                    <TabsList>
                      <TabsTrigger
                        value="minimap"
                        className="py-0.5 text-xs uppercase tracking-wide font-bold"
                      >
                        Minimap
                      </TabsTrigger>
                      <TabsTrigger
                        value="graph"
                        className="py-0.5 text-xs uppercase tracking-wide font-bold"
                      >
                        Graph
                      </TabsTrigger>
                    </TabsList>
                  </Tabs>
                </div>
              ) : selectedPanel === "ai" && agentsEnabled ? (
                <Tabs
                  value={aiPanelTab}
                  onValueChange={(value) => {
                    if (value === "chat" || value === "agents") {
                      setAiPanelTab(value);
                    }
                  }}
                >
                  <TabsList>
                    <TabsTrigger
                      value="chat"
                      className="py-0.5 text-xs uppercase tracking-wide font-bold"
                    >
                      Chat
                    </TabsTrigger>
                    <TabsTrigger
                      value="agents"
                      className="py-0.5 text-xs uppercase tracking-wide font-bold"
                    >
                      Agents
                    </TabsTrigger>
                  </TabsList>
                </Tabs>
              ) : (
                <span className="text-sm text-(--slate-11) uppercase tracking-wide font-semibold flex-1">
                  {selectedPanel === "ai" ? "Chat" : selectedPanel}
                </span>
              )}
              <div
                ref={setHeaderActionsTarget}
                className="sidebar-panel-actions ml-auto min-w-0"
              />
              {selectedPanel === "packages" && (
                <RuntimeStatusToggle section="sidebar" />
              )}
              <Button
                data-testid="close-helper-pane"
                className="m-0"
                size="xs"
                variant="text"
                onClick={() => setIsSidebarOpen(false)}
              >
                <XIcon className="w-4 h-4" />
              </Button>
            </div>
            <Suspense>
              <TooltipProvider>
                {Object.entries(SIDEBAR_PANELS).map(([key, Panel]) => (
                  <LazyActivity
                    key={key}
                    mode={
                      isSidebarOpen && selectedPanel === key
                        ? "visible"
                        : "hidden"
                    }
                  >
                    {Panel}
                  </LazyActivity>
                ))}
              </TooltipProvider>
            </Suspense>
          </div>
        </PanelHeaderActionsContext.Provider>
      </PanelSectionProvider>
    </ErrorBoundary>
  );

  const helperPanel = (
    <Panel
      ref={sidebarRef}
      // This cannot by dynamic and must be constant
      // so that the size is preserved between page loads
      id="app-chrome-sidebar"
      data-testid="helper"
      key={"helper"}
      collapsedSize={0}
      collapsible={true}
      className={cn(
        "dark:bg-(--slate-1) print:hidden hide-on-fullscreen",
        isSidebarOpen && "border-r border-l border-(--slate-7)",
      )}
      minSize={10}
      // We can't make the default size greater than 0, otherwise it will start open
      defaultSize={0}
      maxSize={75}
      onResize={(size, prevSize) => {
        // This means it started closed and is opening for the first time
        if (prevSize === 0 && size === 10) {
          sidebarRef.current?.resize(30);
        }
      }}
      onCollapse={() => setIsSidebarOpen(false)}
      onExpand={() => setIsSidebarOpen(true)}
    >
      <span className="flex flex-row h-full">
        {helpPaneBody} {helperResizeHandle}
      </span>
    </Panel>
  );

  const DEVELOPER_PANELS: Record<PanelType, React.ReactNode> = {
    ...SIDEBAR_PANELS,
    terminal: (
      <Suspense fallback={<TerminalSkeleton />}>
        <LazyTerminal.Component
          visible={
            isDeveloperPanelOpen && selectedDeveloperPanelTab === "terminal"
          }
          onClose={() => setIsDeveloperPanelOpen(false)}
        />
      </Suspense>
    ),
  };

  const bottomPanel = (
    <Panel
      ref={developerPanelRef}
      // This cannot by dynamic and must be constant
      // so that the size is preserved between page loads
      id="app-chrome-panel"
      data-testid="panel"
      key={"panel"}
      collapsedSize={0}
      collapsible={true}
      className={cn(
        "dark:bg-(--slate-1) print:hidden hide-on-fullscreen",
        isDeveloperPanelOpen && "border-t",
      )}
      minSize={10}
      // We can't make the default size greater than 0, otherwise it will start open
      defaultSize={0}
      maxSize={75}
      onResize={(size, prevSize) => {
        // This means it started closed and is opening for the first time
        if (prevSize === 0 && size === 10) {
          developerPanelRef.current?.resize(30);
        }
      }}
      onCollapse={() => setIsDeveloperPanelOpen(false)}
      onExpand={() => setIsDeveloperPanelOpen(true)}
    >
      {panelResizeHandle}
      <div className="flex flex-col h-full">
        {/* Panel header with tabs */}
        <div className="flex items-center justify-between border-b px-2 h-8 bg-background shrink-0">
          <ReorderableList<PanelDescriptor>
            value={devPanelItems}
            setValue={handleSetDevPanelItems}
            getKey={(p) => p.type}
            availableItems={availableDevPanels}
            crossListDrag={{
              dragType: "panels",
              listId: "developer-panel",
              onReceive: handleDevPanelReceive,
            }}
            getItemLabel={(panel) => (
              <span className="flex items-center gap-2">
                <panel.Icon className="w-4 h-4 text-muted-foreground" />
                {panel.label}
              </span>
            )}
            ariaLabel="Developer panel tabs"
            className="flex flex-row gap-1"
            minItems={0}
            onAction={(panel) => openApplication(panel.type)}
            onItemPreloadHint={(panel) => PANEL_PRELOADERS[panel.type]?.()}
            renderItem={(panel) => (
              <div
                className={cn(
                  "text-sm flex gap-2 px-2 pt-1 pb-0.5 items-center leading-none rounded-sm cursor-pointer",
                  selectedDeveloperPanelTab === panel.type
                    ? "bg-muted"
                    : "hover:bg-muted/50",
                )}
              >
                <panel.Icon
                  className={cn(
                    "w-4 h-4",
                    panel.type === "errors" &&
                      errorCount > 0 &&
                      "text-destructive",
                  )}
                />
                {panel.label}
                {panel.type === "ai" && <PendingAIChangesBadge />}
              </div>
            )}
          />
          <div className="border-l border-border h-4 mx-1" />
          <BackendConnectionStatus />
          <LspStatus />
          <div className="flex-1" />
          {selectedDeveloperPanelTab === "packages" && (
            <RuntimeStatusToggle section="developer-panel" />
          )}
          <Button
            size="xs"
            variant="text"
            onClick={() => setIsDeveloperPanelOpen(false)}
          >
            <XIcon className="w-4 h-4" />
          </Button>
        </div>
        {/* Panel content */}
        <Suspense fallback={<div />}>
          <PanelSectionProvider value="developer-panel">
            <div className="flex flex-col flex-1 min-h-0 overflow-hidden">
              {Object.entries(DEVELOPER_PANELS).map(([key, Panel]) => (
                <LazyActivity
                  key={key}
                  mode={
                    isDeveloperPanelOpen && selectedDeveloperPanelTab === key
                      ? "visible"
                      : "hidden"
                  }
                >
                  {Panel}
                </LazyActivity>
              ))}
            </div>
          </PanelSectionProvider>
        </Suspense>
      </div>
    </Panel>
  );

  return (
    <PanelsWrapper>
      <PanelGroup autoSaveId="marimo:chrome:v1:l2" direction={"horizontal"}>
        <TooltipProvider>
          <Sidebar />
        </TooltipProvider>
        {helperPanel}
        <Panel
          id="app-chrome-body"
          data-testid="chrome-body"
          className={cn(isDeveloperPanelOpen && !isSidebarOpen && "border-l")}
        >
          <PanelGroup autoSaveId="marimo:chrome:v1:l1" direction="vertical">
            {appBodyPanel}
            {bottomPanel}
          </PanelGroup>
        </Panel>
        <ContextAwarePanel />
      </PanelGroup>
      <ErrorBoundary>
        <TooltipProvider>
          <Footer />
        </TooltipProvider>
      </ErrorBoundary>
    </PanelsWrapper>
  );
};
