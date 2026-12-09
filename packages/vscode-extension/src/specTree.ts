/** @implements COM-2077 */
import * as vscode from "vscode";
import * as fs from "fs";
import * as path from "path";
import { applyTreeUpdate, changedElementIds, ReloadGate, TreeElement } from "./liveUpdate";

export interface SpecTreeHost {
  callMcp(name: string, args: Record<string, unknown>): Promise<string>;
  treeView(): vscode.TreeView<SpecTreeItem>;
  workspaceState: vscode.Memento;
  log(level: string, message: string): void;
}

export class SpecTreeProvider implements vscode.TreeDataProvider<SpecTreeItem> {
  _onDidChangeTreeData: vscode.EventEmitter<SpecTreeItem | undefined | void> =
    new vscode.EventEmitter<SpecTreeItem | undefined | void>();
  onDidChangeTreeData: vscode.Event<SpecTreeItem | undefined | void> =
    this._onDidChangeTreeData.event;

  constructor(private readonly host: SpecTreeHost) {
    this._expandedAspects = new Set(host.workspaceState.get<string[]>("specEditor.expandedAspects") || []);
    this._expandedElements = new Set(host.workspaceState.get<string[]>("specEditor.expandedElements") || []);
  }

  elements: any[] = [];
  /** @implements COM-2077 at most one full reload per interval, none while expanding */
  reloadGate: ReloadGate = new ReloadGate(
    Math.max(1000, vscode.workspace.getConfiguration("specEditor").get<number>("treeReloadIntervalMs", 30000)),
  );
  _expandedAspects: Set<string> = new Set();
  _aspectItems: Map<string, SpecTreeItem> = new Map();
  _aspectOrder: string[] = [];
  private _elementItems = new Map<string, SpecTreeItem>();
  private _expandedElements = new Set<string>();
  private updateChain: Promise<void> = Promise.resolve();
  /** Elements updated (or removed: null) while a full load is in flight. */
  private changedDuringLoad: Map<string, TreeElement | null> | undefined;
  private reportedAt = new Map<string, number>();

  setExpanded(item: SpecTreeItem, expanded: boolean): void {
    const set = item.contextValue === "element" ? this._expandedElements : this._expandedAspects;
    const key = item.contextValue === "element" ? item.id : item.context?.aspect;
    if (!key) return;
    if (expanded) set.add(key); else set.delete(key);
    item.collapsibleState = expanded ? vscode.TreeItemCollapsibleState.Expanded : vscode.TreeItemCollapsibleState.Collapsed;
    this._saveExpandedState();
  }

  private elementItem(el: any): SpecTreeItem {
    const next = new SpecTreeItem(`${el.id}: ${el.title}`, "",
      el.children?.length
        ? (this._expandedElements.has(el.id) ? vscode.TreeItemCollapsibleState.Expanded : vscode.TreeItemCollapsibleState.Collapsed)
        : vscode.TreeItemCollapsibleState.None,
      { aspect: el.aspect, element: el }, el.id, el.id, el.status);
    next.contextValue = "element";
    const item = this._elementItems.get(el.id);
    if (item) { Object.assign(item, next); return item; }
    this._elementItems.set(el.id, next);
    return next;
  }

  /**
   * Build or reuse a SpecTreeItem for an aspect heading.
   *
   * ⚠️ CRITICAL: VSCode tracks tree items by object identity.
   * Creating a new object for the same aspect on every call causes
   * tree collapse/loss of state after refresh.  Always reuse the
   * cached item when one exists; only create a new object when the
   * cache has no entry for this aspect.
   *
   * DO NOT replace this with a simple "return new SpecTreeItem(...)"
   * — that WILL break the left panel tree after any refresh.
   */
  _makeAspectItem(
    aspect: string,
    collapsible?: vscode.TreeItemCollapsibleState,
  ): SpecTreeItem {
    const els: any[] = this.elements.filter((e: any) => e.aspect === aspect);
    const label = `${this.aspectIcon(aspect)} ${aspect} (${els.length})`;
    const state =
      collapsible ??
      (this._expandedAspects.has(aspect)
        ? vscode.TreeItemCollapsibleState.Expanded
        : vscode.TreeItemCollapsibleState.Collapsed);

    // Reuse cached item to preserve VSCode object identity.
    // Only the label and collapsibleState need updating when elements change.
    const existing = this._aspectItems.get(aspect);
    if (existing) {
      existing.label = label;
      existing.collapsibleState = state;
      // Update context.elements so getChildren() for this aspect sees fresh data
      existing.context = { aspect, elements: els };
      return existing;
    }

    const item = new SpecTreeItem(
      label,
      "",
      state,
      { aspect, elements: els },
      aspect,
    );
    this._aspectItems.set(aspect, item);
    return item;
  }

  /** Return the cached aspect item for incremental fire(), or build one. */
  _getAspectItem(aspect: string): SpecTreeItem {
    return this._aspectItems.get(aspect) ?? this._makeAspectItem(aspect);
  }

  /** Programmatically expand an aspect (used by E2E tests). */
  expandAspect(aspect: string): void {
    this._expandedAspects.add(aspect);
    this._saveExpandedState();
    const els: any[] = this.elements.filter((e: any) => e.aspect === aspect);
    if (els.length === 0) {
      return;
    }
    this.host.treeView().reveal(
      this._makeAspectItem(aspect, vscode.TreeItemCollapsibleState.Expanded),
      {
        expand: true,
        select: false,
      },
    );
  }

  getElementCount(): number {
    return this.elements.length;
  }

  /**
   * Persist expanded aspects to workspaceState so they survive
   * full tree refreshes (fire(undefined)). Called before refresh/removeElement.
   */
  _saveExpandedState(): void {
    void this.host.workspaceState.update("specEditor.expandedAspects", [...this._expandedAspects]);
    void this.host.workspaceState.update("specEditor.expandedElements", [...this._expandedElements]);
  }

  /** Stable IDs and cached items preserve the expansion of every level. */
  refresh(): void {
    for (const id of this._elementItems.keys()) {
      const el = this.elements.find((element) => element.id === id);
      if (el) this.elementItem(el); else this._elementItems.delete(id);
    }
    this._saveExpandedState();
    this._onDidChangeTreeData.fire(undefined);
  }

  removeElement(id: string): void {
    this.reportedAt.delete(id);
    this.changedDuringLoad?.set(id, null);
    const old = this.elements.find((el) => el.id === id);
    if (!old) return;
    this.elements = this.elements.filter((el) => el.id !== id);
    this._elementItems.delete(id);
    this._expandedElements.delete(id);
    for (const parent of this.elements.filter((el) => el.children?.includes(id))) {
      parent.children = parent.children.filter((child: string) => child !== id);
      if (this._elementItems.has(parent.id)) this._onDidChangeTreeData.fire(this.elementItem(parent));
    }
    const hasAspect = this.elements.some((el) => el.aspect === old.aspect);
    this._onDidChangeTreeData.fire(hasAspect ? this._makeAspectItem(old.aspect) : undefined);
    this.updateEmptyState();
  }

  /** @implements COM-2077 — skip file changes already read through element_updated. */
  async applyFileChange(file: string): Promise<void> {
    await this.updateChain;
    const id = path.basename(file, ".md");
    const exists = fs.existsSync(file);
    if (exists && fs.statSync(file).mtimeMs <= (this.reportedAt.get(id) ?? -Infinity)) {
      return Promise.resolve();
    }
    return this.applyUpdate({ elementId: id, action: exists ? "updated" : "deleted", source: "file" });
  }

  /** @implements COM-2077 — serialize updates, reading only the named elements. */
  applyUpdate(data: any): Promise<void> {
    const receivedAt = Date.now();
    this.updateChain = this.updateChain.then(async () => {
      const ids = changedElementIds(data);
      if (data.action === "delete_element" || data.action === "deleted") {
        for (const id of ids) this.removeElement(id);
        return;
      }
      try {
        const changed: TreeElement[] = [];
        for (const id of ids) {
          try {
            const el = JSON.parse(await this.host.callMcp("read_element", { element_id: id }));
            if (!el?.id || el.error) throw new Error(el?.error || "no element");
            changed.push(el);
            this.changedDuringLoad?.set(el.id, el);
            if (data.source !== "file") this.reportedAt.set(id, receivedAt);
          } catch (error) {
            // A failed read keeps the last known element; never a full load.
            this.host.log("WARN", `apply_tree_update: cannot read ${id}: ${String(error)}`);
          }
        }
        if (!changed.length) return;
        const previous = new Map(this.elements.map((el) => [el.id, el]));
        const oldAspects = new Set(this.elements.map((el) => el.aspect));
        const upd = applyTreeUpdate(this.elements, changed);
        this.elements = upd.elements;
        const structuralAspects = new Set<string>();
        for (const el of changed) {
          const old = previous.get(el.id);
          // Keep cached parent child lists consistent after a move or insertion.
          if (old?.parent !== el.parent) {
            for (const parent of this.elements) {
              if (parent.id === old?.parent || parent.id === el.parent) {
                const children = (parent.children || []).filter((id: string) => id !== el.id);
                parent.children = parent.id === el.parent ? [...children, el.id] : children;
                if (this._elementItems.has(parent.id)) this._onDidChangeTreeData.fire(this.elementItem(parent));
              }
            }
            if (old?.aspect) structuralAspects.add(old.aspect);
            if (el.aspect) structuralAspects.add(el.aspect);
          }
          if (!old || old.aspect !== el.aspect) {
            if (old?.aspect) structuralAspects.add(old.aspect);
            if (el.aspect) structuralAspects.add(el.aspect);
          }
          // An ordinary title/status/relationship change refreshes this item only.
          if (this._elementItems.has(el.id)) this._onDidChangeTreeData.fire(this.elementItem(el));
        }
        if ([...structuralAspects].some((aspect) => !oldAspects.has(aspect)
          || !this.elements.some((el) => el.aspect === aspect))) {
          this._onDidChangeTreeData.fire(undefined);
        } else {
          for (const aspect of structuralAspects) this._onDidChangeTreeData.fire(this._makeAspectItem(aspect));
        }
        this.updateEmptyState();
      } catch (error) {
        this.host.log("WARN", `apply_tree_update failed: ${String(error)}`);
      }
    });
    return this.updateChain;
  }

  private updateEmptyState(): void {
    this.host.treeView().message = this.elements.length ? undefined : "No elements yet — select methodology to begin";
    void vscode.commands.executeCommand("setContext", "specEditor.treeEmpty", this.elements.length === 0);
  }

  /** Every full load, including startup and commands, goes through this gate. */
  loadElements(): Promise<void> {
    return this.reloadGate.request(() => this.fetchElements());
  }

  private async fetchElements(): Promise<void> {
    const changed = this.changedDuringLoad = new Map<string, TreeElement | null>();
    try {
      // Start the full fetch immediately after the gate admits it.
      const result: string = await this.host.callMcp("list_all_elements", {});
      const data: any = JSON.parse(result);
      try {
        if (!this._aspectOrder.length) {
          const methodResult: string = await this.host.callMcp("get_methodology", {});
          const methodData: any = JSON.parse(methodResult);
          this._aspectOrder = (methodData.aspects || []).map((a: any) => a.name);
        }
      } catch {
        // Use default order if methodology unavailable
      }
      await this.reloadGate.whenNotExpanding();
      this.elements = overlayChanges(data.elements || [], changed);
      this.reportedAt.clear();
      this.refresh();
      this.updateEmptyState();
    } catch {
      // Preserve the last usable tree when a read fails.
      if (changed.size) return;
      this.host.treeView().message = "Failed to load elements";
      vscode.commands.executeCommand(
        "setContext",
        "specEditor.treeEmpty",
        this.elements.length === 0,
      );
    } finally {
      this.changedDuringLoad = undefined;
    }
  }

  getTreeItem(element: SpecTreeItem): vscode.TreeItem {
    return element;
  }

  /**
   * Return the parent aspect item for an element.
   *
   * ⚠️ CRITICAL: Use _getAspectItem (not _makeAspectItem) so we don't
   * overwrite the cached item's collapsibleState.  Forcing Expanded
   * here would fight the user — if they collapsed the aspect, the
   * tree would auto-expand it on every keyboard navigation.
   */
  getParent(element: SpecTreeItem): vscode.ProviderResult<SpecTreeItem> {
    if (element.contextValue !== "element") return null;
    const el = this.elements.find((el) => el.id === element.id);
    if (!el) return null;
    const parent = this.elements.find((p) => p.id === el.parent);
    return parent ? this.elementItem(parent) : this._getAspectItem(el.aspect);
  }

  async getChildren(element?: SpecTreeItem): Promise<SpecTreeItem[]> {
    this.reloadGate.beginExpand();
    try {
      if (!element) {
        const aspects = [...new Set(this.elements.map((el) => el.aspect || "unknown"))];
        return aspects.sort((a, b) => {
          const ai = this._aspectOrder.indexOf(a);
          const bi = this._aspectOrder.indexOf(b);
          return ai < 0 && bi < 0 ? a.localeCompare(b) : ai < 0 ? 1 : bi < 0 ? -1 : ai - bi;
        }).map((aspect) => this._makeAspectItem(aspect));
      }
      const parent = element.contextValue === "element"
        ? this.elements.find((el) => el.id === element.id) : undefined;
      if (element.contextValue === "element" && !parent) return [];
      return this.elements.filter((el) => parent
        ? parent.children?.includes(el.id)
        : el.aspect === element.context?.aspect && !el.parent)
        .sort((a, b) => a.id.localeCompare(b.id))
        .map((el) => this.elementItem(el));
    } finally {
      // Let VS Code consume the resolved children before admitting a pending
      // reload; expansion itself only reads this provider's local cache.
      setImmediate(() => this.reloadGate.endExpand());
    }
  }

  private aspectIcon(aspect: string): string {
    const icons: Record<string, string> = {
      modules: "\u{1F9E9}",
      user_scenarios: "\u{1F464}",
      user_interface: "\u{1F5A5}\uFE0F",
      ui_states: "\u{1F5A5}\uFE0F",
      data_entities: "\u{1F5C4}\uFE0F",
      nfr: "\u26A1",
      non_functional: "\u26A1",
      implementation: "\u{1F527}",
      metrics: "\u{1F4CA}",
      sources: "\u{1F4C4}",
    };
    return icons[aspect] || "\u{1F4E6}";
  }
}

/**
 * @implements COM-2077 — incremental updates that arrived during a full load are
 * newer than its snapshot, so they are laid over it instead of loading again.
 */
function overlayChanges(snapshot: any[], changes: Map<string, TreeElement | null>): any[] {
  let elements: any[] = snapshot.filter((el) => changes.get(el.id) !== null);
  elements = applyTreeUpdate(elements, [...changes.values()].filter((el): el is TreeElement => !!el)).elements;
  for (const [id, change] of changes) {
    for (const el of elements) {
      const listed = !!el.children?.includes(id);
      const belongs = !!change && el.id === change.parent;
      if (listed && !belongs) el.children = el.children.filter((child: string) => child !== id);
      else if (!listed && belongs) el.children = [...(el.children || []), id];
    }
  }
  return elements;
}

export class SpecTreeItem extends vscode.TreeItem {
  context: any;

  constructor(
    label: string,
    commandId: string,
    collapsibleState: vscode.TreeItemCollapsibleState,
    context?: any,
    elementId?: string,
    clickTarget?: string, // what to pass to viewDiagram on click
    elementStatus?: string, // draft, reviewed, confirmed — for icon color
  ) {
    super(label, collapsibleState);
    this.context = context;
    if (commandId) {
      this.command = { command: commandId, title: label };
    }
    if (elementId || clickTarget) {
      this.id = elementId || clickTarget;
      this.tooltip = elementId
        ? `Click to view ${elementId}`
        : `Click to view ${clickTarget}`;
      this.command = {
        command: "specEditor.viewDiagram",
        title: "View Element",
        arguments: [clickTarget || elementId],
      };
    }

    // Color-coded label by element status
    if (elementStatus) {
      this.description = elementStatus;

      // VSCode TreeItem.color is unreliable across versions.
      // Use colored circle symbol before the label instead.
      const symbolMap: Record<string, string> = {
        draft: "🟠 ", // orange circle
        reviewed: "🟢 ", // green circle
        confirmed: "🔵 ", // blue circle
        deprecated: "⚫ ", // gray circle
      };
      const symbol = symbolMap[elementStatus] || "";
      if (typeof this.label === "string" && symbol) {
        // Only add symbol if not already present
        const labelStr = this.label as string;
        if (
          !labelStr.startsWith("🟠") &&
          !labelStr.startsWith("🟢") &&
          !labelStr.startsWith("🔵") &&
          !labelStr.startsWith("⚫")
        ) {
          this.label = symbol + labelStr;
        }
      }
    }
  }
}

