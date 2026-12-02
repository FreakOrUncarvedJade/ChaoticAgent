import { reactive } from "vue";

type DialogMode = "confirm" | "prompt";

export const dialogState = reactive({
  open: false,
  mode: "confirm" as DialogMode,
  title: "请确认",
  message: "",
  placeholder: "",
  value: "",
  confirmText: "确定",
  cancelText: "取消",
  danger: false,
});

let resolver: ((value: unknown) => void) | null = null;

function openDialog(mode: DialogMode, message: string, options: {
  title?: string;
  confirmText?: string;
  cancelText?: string;
  danger?: boolean;
  placeholder?: string;
  defaultValue?: string;
} = {}) {
  dialogState.open = true;
  dialogState.mode = mode;
  dialogState.message = message;
  dialogState.title = options.title || (mode === "prompt" ? "请填写" : "请确认");
  dialogState.confirmText = options.confirmText || (options.danger ? "删除" : "确定");
  dialogState.cancelText = options.cancelText || "取消";
  dialogState.danger = !!options.danger;
  dialogState.placeholder = options.placeholder || "";
  dialogState.value = options.defaultValue || "";
  return new Promise<unknown>((resolve) => {
    resolver = resolve;
  });
}

export async function askConfirm(message: string, options: {
  title?: string;
  confirmText?: string;
  cancelText?: string;
  danger?: boolean;
} = {}): Promise<boolean> {
  return (await openDialog("confirm", message, options)) === true;
}

export async function askPrompt(message: string, defaultValue = "", options: {
  title?: string;
  confirmText?: string;
  cancelText?: string;
  placeholder?: string;
} = {}): Promise<string | null> {
  return (await openDialog("prompt", message, { ...options, defaultValue })) as string | null;
}

export function settleDialog(ok: boolean) {
  dialogState.open = false;
  const done = resolver;
  resolver = null;
  if (!done) return;
  if (dialogState.mode === "prompt") {
    done(ok ? dialogState.value : null);
  } else {
    done(ok);
  }
}
