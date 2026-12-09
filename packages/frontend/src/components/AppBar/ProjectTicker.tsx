/**
 * @implements WID-108
 * App bar project ticker: project name and logo, plain text — not a button, no click action.
 */
export function ProjectTicker({ name, logo }: { name: string; logo?: string }) {
  return (
    <div className="project-ticker" data-spec-id="WID-108" data-testid="project-ticker">
      {logo && <img className="project-ticker-logo" src={logo} alt="" height={20} />}
      <span className="project-ticker-name">{name}</span>
    </div>
  );
}
