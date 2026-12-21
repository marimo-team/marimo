/* Copyright 2026 Marimo. All rights reserved. */

import { ScrollTextIcon } from "lucide-react";
import React from "react";
import { PanelEmptyState } from "./empty-state";

import "./outline-panel.css";
import { OutlineList } from "./outline/floating-outline";
import { useActiveOutline } from "./outline/useActiveOutline";

const OutlinePanel: React.FC = () => {
  const outline = useActiveOutline();

  if (outline.entries.length === 0) {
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
