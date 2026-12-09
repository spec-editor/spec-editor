/**
 * @implements SCR-010
 *
 * Public surface of the Timeline screen: the screen itself plus the slot
 * types its child widgets are fed through — the resolved capsules of the
 * time-resolution widget (WID-037), and the
 * per-element detail fields the detail widget (WID-041) renders. A caller
 * (`views/timeline/TimelineView.tsx`, or a test) imports from here rather
 * than reaching into the widget modules one by one.
 */
export {
  TimelineScreen,
  type TimelineAgentRunCapsule,
  type TimelineDeployCapsule,
  type TimelineElementDetails,
  type TimelineIncidentCapsule,
  type TimelineResolvedItems,
  type TimelineScreenProps,
} from "./TimelineScreen";
