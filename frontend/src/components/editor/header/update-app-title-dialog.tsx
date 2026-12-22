/* Copyright 2026 Marimo. All rights reserved. */

import { useAtomValue } from "jotai";
import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import {
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useAppConfig } from "@/core/config/config";
import { useRequestClient } from "@/core/network/requests";
import { canEditAtom } from "@/core/notebook";
import { useFilename } from "@/core/saving/filename";
import { prettyError } from "@/utils/errors";
import { Paths } from "@/utils/paths";

export function UpdateAppTitleDialog({ onClose }: { onClose: () => void }) {
  const filename = useFilename();
  const fallback = Paths.basename(filename ?? "") || "Untitled Notebook";
  const { app_title } = useAppConfig();
  const { saveAppConfig } = useRequestClient();
  const canEdit = useAtomValue(canEditAtom);
  const id = useId();
  const [title, setTitle] = useState(app_title ?? "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string>();
  const nextTitle = title.trim() || null;
  const disabled = saving || !canEdit || nextTitle === (app_title ?? null);

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    if (disabled) {
      return;
    }
    setSaving(true);
    setError(undefined);
    try {
      await saveAppConfig({ config: { app_title: nextTitle } });
      onClose();
    } catch (cause) {
      setError(prettyError(cause));
      setSaving(false);
    }
  };

  return (
    <DialogContent className="sm:max-w-md">
      <DialogHeader>
        <DialogTitle>Update app title</DialogTitle>
        <DialogDescription className="break-all font-mono">
          {fallback}
        </DialogDescription>
      </DialogHeader>
      <form className="flex flex-col gap-5" onSubmit={save}>
        <div className="space-y-2">
          <Label htmlFor={id}>App title</Label>
          <Input
            id={id}
            value={title}
            disabled={saving || !canEdit}
            placeholder={fallback}
            onChange={(event) => setTitle(event.target.value)}
            aria-describedby={`${id}-help`}
          />
          <p className="text-xs text-muted-foreground" id={`${id}-help`}>
            Shown in the browser tab. Leave blank to use the filename.
          </p>
        </div>
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
        <DialogFooter>
          <Button
            type="button"
            variant="outline"
            onClick={onClose}
            disabled={saving}
          >
            Cancel
          </Button>
          <Button type="submit" disabled={disabled}>
            {saving ? "Saving…" : "Save"}
          </Button>
        </DialogFooter>
      </form>
    </DialogContent>
  );
}
