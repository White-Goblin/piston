// Adapted from rossimo/decky-pip (BSD-3-Clause)
import * as DFL from "@decky/ui";

export enum UIComposition {
  Hidden = 0,
  Notification = 1,
  Overlay = 2,
  Opaque = 3,
  OverlayKeyboard = 4,
}

type UseUIComposition = (composition: UIComposition) => {
  releaseComposition: () => void;
};

// Steam's internal hook that keeps the UI composited above the running game
const isCompositionHook = (f: unknown): boolean => {
  if (typeof f !== "function") return false;
  const src = f.toString();
  return (
    src.includes("AddMinimumCompositionStateRequest") &&
    src.includes("ChangeMinimumCompositionStateRequest") &&
    src.includes("RemoveMinimumCompositionStateRequest") &&
    !src.includes("m_mapCompositionStateRequests")
  );
};

// Older Steam clients (webpack, Decky 3) export the hook from a module; newer ones (ES modules, Decky 4)
// keep it as a module-private variable that only `findVar` can reach. Both lookups go through the loader's
// `@decky/ui`, so a function missing from the running loader is simply skipped.
const lookup = (): UseUIComposition | undefined => {
  const ui = DFL as any;
  try {
    const exported = ui.findModuleChild?.((m: any) => {
      if (typeof m !== "object" || m === null) return undefined;
      for (const prop in m) if (isCompositionHook(m[prop])) return m[prop];
    });
    if (exported) return exported;
  } catch {}
  try {
    return ui.findVar?.(isCompositionHook);
  } catch {
    return undefined;
  }
};

const found = lookup();
if (!found) console.error("Piston: Steam's UI composition hook was not found; overlays may draw under the game");

// A no-op stand-in keeps the overlays rendering when the hook cannot be found
export const useUIComposition: UseUIComposition = found ?? (() => ({ releaseComposition: () => {} }));
