/* Copyright 2026 Marimo. All rights reserved. */

import { ActivityIcon } from "lucide-react";
import { PanelEmptyState } from "./empty-state";

export default function TracingPanel() {
  return (
    <PanelEmptyState
      title="No traces"
      description="Cell executions will appear here."
      icon={<ActivityIcon />}
    />
  );
}
