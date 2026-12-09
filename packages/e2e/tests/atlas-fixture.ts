import type { Page } from "@playwright/test";

/** Exercise the built plugin, supplying a prepared catalogue derived from the
 * fixture's authoritative snapshot through the public host port.
 * @implements REQ-178 @implements REQ-180 @implements REQ-183 */
export async function atlasFixture(page: Page, options: { older?: boolean; prepared?: boolean; pendingPrepared?: boolean; pendingSnapshot?: boolean; untraced?: boolean } = {}) {
  let realEntry = "";
  await page.route("**/plugins/atlas/manifest.json", async route => {
    const response = await route.fetch();
    const manifest = await response.json();
    realEntry = new URL(manifest.entry, response.url()).href;
    await route.fulfill({ response, json: { ...manifest, version: options.older ? "0.1.0" : manifest.version, entry: "/e2e-atlas-entry.js" } });
  });
  await page.route("**/e2e-atlas-entry.js", async route => {
    await route.fulfill({ contentType: "text/javascript", headers: { "Access-Control-Allow-Origin": "*" }, body: `
      import register from ${JSON.stringify(realEntry)};
      export default function(shell) {
        const metrics = window.__atlasEmbeddingTest = { mounts: 0, unmounts: 0, launches: [], changes: [] };
        ${options.pendingPrepared ? `shell.atlas.loadPrepared = () => new Promise(() => {});` : ""}
        ${options.pendingSnapshot ? `shell.atlas.loadSnapshot = () => new Promise(() => {});` : ""}
        ${options.untraced ? `
        shell.atlas.loadPrepared = () => shell.atlas.loadSnapshot().then(({ snapshot }) => ({ schemaVersion: 1, projectId: snapshot.sourcePath,
          projectName: snapshot.projectName, sourceRevision: snapshot.revision, fixtures: [] }));` : ""}
        ${options.prepared ? `
        let catalog;
        shell.atlas.loadPrepared = () => catalog ??= shell.atlas.loadSnapshot().then(packet => {
          const snapshot = packet.snapshot;
          const ids = new Set(snapshot.elements.map(e => e.id));
          const record = snapshot.relationships.find(r => r.source !== r.target && ids.has(r.source) && ids.has(r.target));
          if (!record) throw new Error('Fixture needs a real relationship');
          const elementIds = [record.source, record.target], relationshipIds = [record.id];
          const view = {
            schemaVersion: 1, id: 'fixture-prepared-traces', title: 'Fixture scenario traces', summary: 'A captured fixture relationship',
            projectId: snapshot.sourcePath, sourceRevision: snapshot.revision, requestId: null,
            producer: { name: 'E2E fixture', kind: 'fixture', description: 'An authoritative snapshot relationship' },
            scope: { label: 'Fixture', description: 'One exact walk', completeness: 'partial', elementIds, relationshipIds },
            initialFocus: null, lenses: [], findings: [], coverage: null, work: null, narration: null,
            traces: { title: 'Fixture traces', definition: 'Exact captured relationship', anchorIds: [record.source], paths: [
              { id: 'fixture-path', title: 'Captured relationship', explanation: 'A real fixture record', completeness: 'complete', evidenceState: 'current', elementIds, relationshipIds, evidence: [] }
            ] }
          };
          return { schemaVersion: 1, projectId: snapshot.sourcePath, projectName: snapshot.projectName, sourceRevision: snapshot.revision,
            fixtures: [{ id: 'catalogue-entry', title: view.title, validation: { view, diagnostics: [] } }] };
        });` : ""}
        register({ ...shell, api: { ...shell.api, registerView(view) {
          const Inner = view.component;
          function Observed(props) {
            const latest = shell.React.useRef(props); latest.current = props;
            shell.React.useEffect(() => {
              metrics.mounts++; metrics.launches.push(props.initialView ?? null);
              return () => { metrics.unmounts++; };
            }, []);
            const onViewChange = shell.React.useCallback(state => {
              metrics.changes.push(state); latest.current.onViewChange?.(state);
            }, []);
            return shell.React.createElement(Inner, { ...props, onViewChange: props.onViewChange ? onViewChange : undefined });
          }
          shell.api.registerView({ ...view, component: Observed });
        } } });
      }
    ` });
  });
}

