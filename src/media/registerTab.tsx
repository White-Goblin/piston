import {
  ErrorBoundary,
  PanelSection,
  PanelSectionRow,
  afterPatch,
  createReactTreePatcher,
  findInReactTree,
  findModuleByExport,
  findModuleScopeByVar,
  getReactRoot,
} from "@decky/ui";
import { FaMusic } from "react-icons/fa";
import { useCard } from "./card";
import { MediaCardBody } from "./MediaCard";
import { setRegistered } from "./tabState";

/**
 * A top-level tab of Steam's Quick Access menu, next to (not inside) the Decky tab.
 *
 * Steam renders the menu from an array of tab entries; Decky appends its own entries (marked `decky`) to that array on every
 * render and counts the `decky` ones to avoid adding them twice. We append one more entry, NOT marked `decky`, so Decky's own
 * bookkeeping is untouched. `tabsHook.add` must never be used for this: it makes Decky push its tabs again on every render and
 * corrupts the menu. How we reach the array depends on the Decky version:
 *
 * - Decky Loader 3.x calls `DeckyPluginLoader.tabsHook.render(existingTabs, visible)` on every render: we wrap that function.
 * - Decky Loader 4.0 binds its renderer once at start-up, so wrapping it does nothing. We patch Steam's Quick Access menu the
 *   same way Decky does (an after-patch on the menu component, then on the inner component that holds the tabs) and append
 *   our entry there.
 *
 * Both depend on internals, so everything is feature-detected and guarded: when anything is missing the function returns null
 * and the card stays in the Piston panel.
 */

const TAB_KEY = 998;
const QAM_BROWSER_VIEW = "QuickAccessMenuBrowserView";
const QAM_EMBEDDED = "QuickAccessMenuEmbedded";

function MediaTab() {
  const { card, config, now } = useCard();
  return (
    <ErrorBoundary>
      <PanelSection title="Now playing">
        <PanelSectionRow>
          {card.active ? <MediaCardBody card={card} config={config} now={now} /> : <div style={{ opacity: 0.7 }}>Nothing playing</div>}
        </PanelSectionRow>
      </PanelSection>
    </ErrorBoundary>
  );
}

const newEntry = () => ({ key: TAB_KEY, title: "Piston", tab: <FaMusic />, panel: <MediaTab />, piston: true });

/** Appends our entry to Steam's tab array once and remembers the array, so the entry can be taken out again. */
function makeAppender() {
  const entry = newEntry();
  let enabled = true;
  let lastTabs: any[] | undefined;
  return {
    append(existing: unknown) {
      if (!enabled || !Array.isArray(existing)) return;
      lastTabs = existing;
      if (!existing.some((t) => t && t.piston)) existing.push(entry);
    },
    disable() {
      enabled = false;
      if (lastTabs) {
        const i = lastTabs.findIndex((t) => t && t.piston);
        if (i >= 0) lastTabs.splice(i, 1);
      }
    },
  };
}

/** Decky Loader 3.x: wrap `tabsHook.render`. */
function registerWithRenderWrap(hook: any): (() => void) | null {
  if (!hook || typeof hook.render !== "function" || !Array.isArray(hook.tabs)) return null;
  const original = hook.render;
  const appender = makeAppender();
  const wrapped = function (this: unknown, existing: any, visible: any) {
    const result = original.call(this, existing, visible); // Decky's own logic first, untouched
    try {
      appender.append(existing);
    } catch (e) {
      console.warn("Piston: could not add the media tab", e);
    }
    return result;
  };
  hook.render = wrapped;
  return () => {
    if (hook.render === wrapped) hook.render = original; // else another plugin wrapped us: ours stays, disabled
    appender.disable();
  };
}

const typeIncludes = (name: string) => (e: any) => {
  try {
    return typeof e?.type?.toString === "function" && e.type.toString().includes(name);
  } catch {
    return false;
  }
};

function findQamModule(): any {
  let module: any;
  try {
    module = findModuleScopeByVar(typeIncludes(QAM_BROWSER_VIEW));
  } catch {
    module = undefined;
  }
  if (!module) {
    try {
      module = findModuleByExport(typeIncludes(QAM_BROWSER_VIEW));
    } catch {
      module = undefined;
    }
  }
  return module;
}

/** Points the already mounted menu at the current (patched or restored) render function, as Decky itself does. */
function refreshMountedMenu(renderers: any[]) {
  const root = getReactRoot(document.getElementById("root") as any);
  const node = root && findInReactTree(root, (n: any) => renderers.includes(n?.elementType));
  if (node?.elementType) {
    node.type = node.elementType.type;
    if (node.alternate) node.alternate.type = node.type;
  }
}

/** Decky Loader 4.0: patch Steam's Quick Access menu ourselves. */
function registerWithMenuPatch(): (() => void) | null {
  const module = findQamModule();
  if (!module) return null;
  const values = Object.values(module);
  const renderers = [values.find(typeIncludes(QAM_BROWSER_VIEW)), values.find(typeIncludes(QAM_EMBEDDED))].filter(
    (r: any) => r && typeof r.type === "function"
  );
  if (renderers.length === 0) return null;

  const appender = makeAppender();
  const handler = createReactTreePatcher(
    [(tree: any) => findInReactTree(tree, (node: any) => node?.props?.onFocusNavDeactivated)],
    (_args: any[], ret: any) => {
      try {
        appender.append(findInReactTree(ret, (x: any) => Array.isArray(x?.props?.tabs))?.props?.tabs);
      } catch (e) {
        console.warn("Piston: could not add the media tab", e);
      }
      return ret;
    },
    "PistonMediaTab"
  );
  const patches = renderers.map((r) => afterPatch(r, "type", handler));
  try {
    refreshMountedMenu(renderers);
  } catch (e) {
    console.warn("Piston: the media tab shows after the menu is next opened", e);
  }

  return () => {
    appender.disable(); // the patched inner component may stay in the tree until the next render: it then adds nothing
    for (const p of patches) {
      try {
        p.unpatch();
      } catch (e) {
        console.warn("Piston: could not remove the media tab patch", e);
      }
    }
    try {
      refreshMountedMenu(renderers);
    } catch {
      // the disabled patch stays harmless until the menu remounts
    }
  };
}

/** Returns the function that removes the tab, or null when the tab cannot be registered (the panel card is then used). */
export function registerMediaTab(): (() => void) | null {
  let remove: (() => void) | null = null;
  try {
    remove = registerWithRenderWrap((window as any).DeckyPluginLoader?.tabsHook);
  } catch (e) {
    console.warn("Piston: the Decky 3 media tab hook failed", e);
  }
  if (!remove) {
    try {
      remove = registerWithMenuPatch();
    } catch (e) {
      console.warn("Piston: the media tab patch failed", e);
      remove = null;
    }
  }
  if (!remove) {
    console.warn("Piston: media tab not available, the card stays in the panel");
    setRegistered(false);
    return null;
  }
  setRegistered(true);
  const unregister = remove;
  return () => {
    try {
      unregister();
    } catch (e) {
      console.warn("Piston: could not remove the media tab", e);
    }
    setRegistered(false);
  };
}
