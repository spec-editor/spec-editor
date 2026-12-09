# Visualization libraries and approach evaluation

Research date: 17 October 2026. Recommendations are provisional until the milestone 2 experiments in the [implementation plan](implementation-plan.md). This comparison is documentation and source/API research, not a benchmark report. Implementation now uses React Flow and a Dagre worker as the baseline; see the [stack decision](decisions/0001-rust-typescript-stack.md) and [implementation status](implementation-status.md) for actual delivery and checks.

Hard constraints: permissive open-source licensing throughout; desktop and touch testing from milestone 0; source fidelity; continuous navigation; domain-appropriate notation; thousands of elements and tens of thousands of links. Published demos and repository main branches are evidence to investigate, rather than proof that a pinned released package supports our use case.

## Recommended starting choices

| Responsibility | Preferred starting candidate | Why | Decision still needed |
| --- | --- | --- | --- |
| Rich 2D notation/detail | React Flow core, MIT | Already used in Spec Editor; custom React nodes and SVG edges, viewport controls, minimap, and selection fit the first real-data journey. | Measure visible-card budget, nested groups, touch gestures, and transitions to a dense overview. UML glyphs and semantic rules remain our responsibility. |
| Large-map semantic zoom and routing | MSAGL.js, MIT | Particularly relevant map-like tile-pyramid approach, SVG/WebGL renderers, and a separate layout core. | Verify released API availability, stable coordinates, grouping support, custom notation, worker integration, and camera handoff. Adopt its renderer only if the experiment justifies another engine. |
| Simple directed layout baseline | Dagre, MIT | Familiar existing integration and a small starting point for layered dependency views. | It does not establish UML/BPMN semantics or solve all compound/port/constraint cases. Keep it replaceable. |
| Free compound-graph constraints | Cytoscape.js + fCoSE, MIT | Fixed-node, alignment, and relative-placement constraints are useful for spatial stability. | Evaluate as a layout option only if Dagre/MSAGL cannot satisfy the required constrained view. Avoid another full renderer by default. |
| 3D aspect planes | Three.js, MIT | Direct control over plane transforms, instancing, camera, and picking, independent of graph semantics. | Compare orthographic/perspective views, touch controls, label readability, and the face-on transition. |
| BPMN viewing | bpmn-visualization, Apache-2.0 code | A permissively licensed specialized BPMN viewer with highlighting/overlays. | Validate supported constructs, assets/notices, touch/camera integration, and its dependency on archived mxGraph. Conditional candidate, not a final dependency decision. |
| BPMN semantic XML | bpmn-moddle, MIT | BPMN model/XML support without adopting the custom-licensed bpmn-js viewer. | Ensure compiler validation and source mapping survive serialization. This is not a layout engine. |
| BPMN initial layout | bpmn-auto-layout, MIT, or supplied DI | A dedicated BPMN geometry path is more appropriate than arbitrary force placement. | Released 1.x has important limitations; 2.x is prerelease at the research date. Pin/test the chosen version and supported subset. |

Begin with React Flow plus a replaceable worker layout. Run the MSAGL overview experiment early because adaptive navigation is central to the product. The potential result is a GPU overview and rich 2D detail sharing geometry and navigation; if one engine meets both needs, prefer the simpler integration. Three.js handles the separate 3D projection. A specialized BPMN adapter earns its place through semantic fidelity and interaction tests.

## Existing projects examined

### React Flow and the current Spec Editor frontend

[React Flow viewport documentation](https://reactflow.dev/learn/concepts/the-viewport) describes pan/zoom configuration suitable for a design-tool-style canvas. The [performance guide](https://reactflow.dev/learn/advanced-use/performance) emphasizes memoization, selective state subscriptions, collapsing large trees, and avoiding expensive styling. [Core licensing is MIT](https://github.com/xyflow/xyflow/blob/main/LICENSE); exclude separately licensed paid examples from the implementation.

Spec Editor already uses React Flow, Dagre, profile mappings, and UML/ER cards. This makes it the lowest-friction baseline. Preserve those useful patterns while replacing the narrower graph projection and introducing source maps. Semantic zoom, stable grouping, and notation validation need an application layer above the renderer. Test projected/visible content rather than putting every detailed card in the DOM.

### Microsoft MSAGL.js

The [official introduction](https://microsoft.github.io/msagljs/docs/intro/) separates the layout core, drawing layer, and SVG/WebGL renderers, and describes the project as under development. Its [2026 semantic-zoom paper](https://arxiv.org/abs/2605.17498) describes ranked readable labels, tile pyramids, and obstacle-avoiding sleeve routing. This is the closest researched technical approach to the requested map-like zoom. Its [license is MIT](https://github.com/microsoft/msagljs/blob/main/LICENSE).

The authors report graphs up to 32,768 nodes and 236,978 edges; those are their benchmark results, not measurements of our application. The [core API documentation](https://microsoft.github.io/msagljs/docs/api/) exposes layout/routing choices. Verify exactly which features exist in the selected npm release versus repository source before relying on them.

The [sleeve demo source](https://github.com/microsoft/msagljs/blob/main/examples/webgl-sleeve/src/app.ts) rejects graphs containing subgraphs. Consequently its flat-graph demo does not prove support for our nested aspect/group semantics. The experiment must test compiler-owned aggregation, per-region graphs, and integration with an external hierarchy. Its [tile-map implementation](https://github.com/microsoft/msagljs/blob/main/modules/core/src/layout/core/tileMap.ts) is valuable evidence for multiscale rendering, independently of adopting the complete viewer.

### Dagre and fCoSE

[Dagre](https://github.com/dagrejs/dagre) provides directed graph layout under MIT and is already used locally. It is a baseline for measuring directed UML dependency arrangements. Compound graphs, ports, and incremental stability require explicit experiments; a successful flat layout is insufficient evidence.

[fCoSE](https://github.com/iVis-at-Bilkent/cytoscape.js-fcose) supports compound graphs and constraints for fixed positions, alignment, and relative placement. It and [Cytoscape.js](https://github.com/cytoscape/cytoscape.js) use MIT. Evaluate constrained layouts with previous positions for general dependency neighborhoods; process lanes and sequence timing need specialized rules. Prefer local/scope layout jobs over an always-running whole-project force simulation.

### Three.js

[Three.js](https://github.com/mrdoob/three.js) uses MIT. [InstancedMesh](https://threejs.org/docs/pages/InstancedMesh.html) and [Raycaster](https://threejs.org/docs/pages/Raycaster.html) provide useful building blocks for repeated aggregate glyphs and hit testing. It supplies rendering, rather than notation, knowledge-graph grouping, or layout.

Use the graph's established local 2D geometry for each plane. Prototype aggregate planes and selected bundles, then transfer the active plane to the 2D notation view. Compare the cylindrical and exploded arrangements by endpoint identification, readability, navigation speed, and touch usability; visual attractiveness alone cannot select the projection.

### Permissive BPMN components

[bpmn-visualization](https://process-analytics.github.io/bpmn-visualization-js/) provides BPMN viewing, navigation, element styling, and overlays. Its [code license is Apache-2.0](https://github.com/process-analytics/bpmn-visualization-js/blob/master/LICENSE). The [package manifest](https://github.com/process-analytics/bpmn-visualization-js/blob/master/package.json) includes mxGraph 4.2.2; the [mxGraph repository is archived](https://github.com/jgraph/mxgraph). This creates a concrete maintenance consideration for the adapter.

The viewer documents a supported-element matrix with varying maturity, and some glyphs have separate asset attributions. The trial must verify the required subset and license notices; do not advertise comprehensive standards conformance merely because the input is BPMN XML. If the viewer fails these gates, implement the agreed BPMN subset with our own permissively licensed SVG glyphs over the shared 2D geometry/interaction layer, keeping BPMN semantic XML and source maps unchanged.

[bpmn-moddle](https://github.com/bpmn-io/bpmn-moddle) supplies a separate MIT model/XML component. [bpmn-auto-layout 1.3.0](https://github.com/bpmn-io/bpmn-auto-layout/blob/v1.3.0/README.md) is MIT but lays out only the first participant's process in a collaboration, collapses subprocesses, and omits several constructs including message-flow layout. The [2.0.0-alpha.2 documentation](https://github.com/bpmn-io/bpmn-auto-layout/blob/v2.0.0-alpha.2/README.md) describes a broader collaboration-capable API returning XML and warnings. Stable and prerelease behavior must not be conflated. At the research date the npm `latest` tag is 1.3.0 and `next` is 2.0.0-alpha.2.

Initially accept prepared BPMN Diagram Interchange geometry for richer examples if the released auto-layout subset is insufficient. Existing DI geometry should survive import. Any auto-layout experiment is an explicit initial/Arrange operation, not an operation triggered by every zoom. A graph-to-BPMN compiler still has to supply process/control-flow semantics; none of these packages can infer them from arbitrary requirement links.

## Other options and exclusions

| Project | Finding | Disposition |
| --- | --- | --- |
| AntV G6, MIT | Generic graph framework with grouping, custom graphics, and interaction optimizations. Its [viewport-transform optimization](https://g6.antv.antgroup.com/manual/behavior/optimize-viewport-transform) hides selected content during movement; that is distinct from a complete semantic-zoom hierarchy. | Reserve alternative if the MSAGL/React Flow experiments fail the required rendering or gesture budget. |
| ELK/elkjs | Strong diagram-layout candidate, but [EPL-2.0](https://github.com/kieler/elkjs/blob/master/LICENSE.md). | Excluded by the requested permissive-only constraint. |
| Eclipse Sprotty | Model-driven diagram framework, but [EPL-2.0](https://github.com/eclipse-sprotty/sprotty/blob/main/LICENSE). | Excluded under the same constraint. |
| bpmn-js | Specialized viewer/editor with a [custom license requiring the bpmn.io watermark](https://github.com/bpmn-io/bpmn-js/blob/develop/LICENSE). | Excluded. Other bpmn-io packages are assessed individually; their licenses differ. |
| tldraw | Useful [camera](https://tldraw.dev/sdk-features/camera) and [culling/performance](https://tldraw.dev/sdk-features/performance) reference. Its [SDK production license](https://tldraw.dev/community/license) requires a license key. | Interaction reference only; excluded as a dependency. |
| Commercial graph SDKs | Contradict the chosen licensing constraint. | Outside the shortlist. |

## Experiments before committing to engines

Use identical canonical snapshots and typed projections across candidates. Record library versions, publication/commit provenance, device, OS/browser, viewport size, device pixel ratio, and source fingerprints. Package-lock license inspection must include transitive code dependencies and shipped assets.

| Experiment | Compare | Questions that decide adoption |
| --- | --- | --- |
| A — Continuous 2D navigation | React Flow with bounded detail versus MSAGL WebGL overview and detail handoff | Does pinch keep its anchor? Are labels readable? Can selection and source IDs survive level changes? Does nested aggregation work? What are frame-time and memory costs? |
| B — Dynamic placement | Dagre baseline versus MSAGL; fCoSE if constraints demand it | Can an expanded group keep pins and source anchors? How much do unaffected nodes move? Are ports/labels/parallel edges readable? Can jobs run without main-thread stalls? |
| C — Layered projection | Three.js cylinder versus exploded planes and face-on detail | Can users identify endpoints/directions, select a layer on touch, and return without losing context? What information becomes occluded? |
| D — Notation bridge | UML compiler plus a small BPMN fixture through bpmn-visualization | Can both use the same inspector and history? Are all required glyphs correct? Can we control native camera behavior and identify unsupported elements? |
| E — Updates | Add/change a branch while a view is open | Are pins and unaffected groups stable? Do stale workers get discarded? Are partial data and old evidence visible as such? |

Test a real Spec Editor snapshot and stress fixtures around 3,000/20,000 and 10,000/100,000 elements/relationships. Include parallel records, cycles, deep nesting, large neighborhoods, long text, and missing targets. Report total graph size and actual visible object counts separately. Begin physical touch tests with milestone 0 and repeat them on real data and candidate renderers.

Make decisions in this order: source/semantic fidelity; licensing; usable pointer/touch navigation; readability; measured performance; integration and maintenance cost. No numerical library scores are assigned before running these experiments.

## ER layout review — 18 October 2026

| Approach | Evidence and license | Decision for this increment |
| --- | --- | --- |
| Dagre layered ranks | Existing MIT dependency; suitable for directed flows. Reciprocal associations made the real ER component a staircase, while independent routing shared long paths. | Keep for BPMN, traces, and the bounded large-component fallback; replace placement of small ER association components. |
| [WebCola](https://github.com/tgdwyer/WebCola) | MIT; constraint-based stress minimization, variable rectangles and non-overlap constraints. [Official example](https://github.com/tgdwyer/WebCola/blob/master/website/examples/smallnonoverlappinggraph.html). | Selected, pinned at 3.4.0, run synchronously inside the atlas worker. Use our row-aware router to preserve canonical field ports and metadata. |
| [Cytoscape fCoSE](https://github.com/iVis-at-Bilkent/cytoscape.js-fcose) | MIT; compound spring embedding with constraints. | Keep as a large/compound-layout candidate. No comparative performance result claimed; adopting the Cytoscape integration is unnecessary for this small ER increment. |
| [ELK/libavoid](https://eclipse.dev/elk/blog/posts/2022/22-11-17-libavoid.html) | ELK EPL-2.0; libavoid LGPL integration. | Excluded by the user's permissive-only policy. No code from these projects is incorporated. |

A layout engine alone does not solve connector congestion. The chosen approach combines WebCola placement with independently implemented orthogonal visibility-grid routing, ordered ports, alternate sides, penalties for crossings/shared paths, lane separation and bounded rerouting. [Recorded real-data metrics](er-layout-benchmark.json) show 40 → 1 crossings/T junctions and zero remaining shared connector segments, retaining all 13 records. The result supports this local choice, not a universal ranking of layout engines.
