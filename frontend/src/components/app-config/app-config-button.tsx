/* Copyright 2026 Marimo. All rights reserved. */

import { useAtom, useSetAtom } from "jotai";
import { SettingsIcon } from "lucide-react";
import { Button as EditorButton } from "../editor/inputs/Inputs";
import {
  Dialog,
  DialogContent,
  DialogTitle,
  DialogTrigger,
} from "../ui/dialog";
import { Tooltip } from "../ui/tooltip";
import { settingDialogAtom } from "./state";
import {
  activeUserConfigCategoryAtom,
  UserConfigForm,
} from "./user-config-form";

interface Props {
  disabled?: boolean;
  tooltip?: string;
}

export const ConfigButton: React.FC<Props> = ({
  disabled = false,
  tooltip = "Open notebook settings",
}) => {
  const [initialSource, setSource] = useAtom(settingDialogAtom);
  const setCategory = useSetAtom(activeUserConfigCategoryAtom);
  return (
    <Dialog
      open={initialSource !== null}
      onOpenChange={(open) => {
        if (open) {
          setCategory("display");
        }
        setSource(open ? "notebook" : null);
      }}
    >
      <DialogTrigger asChild={true}>
        <EditorButton
          aria-label="Config"
          data-testid="app-config-button"
          shape="circle"
          size="small"
          className="h-[27px] w-[27px]"
          disabled={disabled}
          color={disabled ? "disabled" : "hint-green"}
        >
          <Tooltip content={tooltip}>
            <SettingsIcon strokeWidth={1.8} />
          </Tooltip>
        </EditorButton>
      </DialogTrigger>
      <DialogContent className="flex flex-col gap-0 w-[94vw] h-[90vh] overflow-hidden sm:max-w-5xl top-[5vh] p-0 font-prose [&>button:last-child]:top-3">
        <UserConfigForm initialSource={initialSource ?? "user"}>
          <DialogTitle className="text-base font-semibold">
            Settings
          </DialogTitle>
        </UserConfigForm>
      </DialogContent>
    </Dialog>
  );
};
