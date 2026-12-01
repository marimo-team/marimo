/* Copyright 2026 Marimo. All rights reserved. */

import { useAtomValue } from "jotai";
import { ScrollTextIcon } from "lucide-react";
import React from "react";
import { notebookOutline } from "../../../../core/cells/cells";
import { PanelEmptyState } from "./empty-state";

import "./outline-panel.css";
import { OutlineList } from "./outline/floating-outline";
import { useActiveOutline } from "./outline/useActiveOutline";

const OutlinePanel: React.FC = () => {
  const { items } = useAtomValue(notebookOutline);
  const outline = useActiveOutline(items);

  if (items.length === 0) {
    return (
      <PanelEmptyState
        title="No outline found"
        description="Add markdown headings to your notebook to create an outline."
        icon={<ScrollTextIcon />}
      />
    );
  }

  return <OutlineList {...outline} />;
};

export default OutlinePanel;
